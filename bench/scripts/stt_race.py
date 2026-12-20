"""로컬 실시간 받아쓰기 맞붙기 (직접 하네스, 가상 시계).

wav를 100ms씩 넣으며 엔진이 계산하는 데 걸린 시간을 시계에 더한다: 조각이 도착한 시각과 직전 계산이 끝난 시각 중 늦은
때부터 계산을 시작하고, 끝난 시각에 나온 글을 화면에 뜬 것으로 본다. 실시간으로 흘려보낸 것과 같은 지연이 나오면서,
엔진이 실시간보다 빠르면 기다리지 않고 끝난다 (엔진이 한 번에 하나씩 계산한다는 가정).

엔진: rolling-<모델>(지금 방식: 2초마다 버퍼를 다시 받아쓰고 두 번 같으면 확정), voxtral-<지연ms>(mlx-audio 4bit),
wlk-voxtral(WhisperLiveKit Voxtral 6bit, 지연 480ms 고정), wlk-simul-<모델>(WhisperLiveKit SimulStreaming AlignAtt, MLX 전체),
sensevoice, qwen3asr (뒤의 둘은 소리 크기로 발화를 나눠 말이 끝나면 한 번 받아씀).
계산이 실시간보다 밀리면 그동안 도착한 조각을 모아 한 번에 넣는다 (실제 서비스가 앞 계산이 끝나면 쌓인 소리를 처리하는 것과 같게)

사용법: bench/.venv-stt/bin/python stt_race.py <wav> <정답 json> <엔진...> [--out 결과.json]
모델은 data/worker/models/hf(HF_HOME)에 받는다
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.environ["HF_HOME"] = os.path.join(ROOT, "data", "worker", "models", "hf")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
# WhisperLiveKit의 PyTorch Whisper는 받는 곳을 안 주면 ~/.cache/whisper에 받는다: 프로젝트 안으로 돌린다
os.environ["XDG_CACHE_HOME"] = os.path.join(ROOT, "data", "worker", "models", "xdg")

import json  # noqa: E402
import resource  # noqa: E402
import time  # noqa: E402

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from stt_metrics import evaluate  # noqa: E402

SR = 16000
CHUNK = 1600  # 100ms
WHISPER = {"turbo": "mlx-community/whisper-large-v3-turbo", "small": "mlx-community/whisper-small-mlx",
           "base": "mlx-community/whisper-base-mlx"}


class Rolling:
    """서버 rolling 방식(LocalAgreement)을 줄여 옮긴 것: 2초마다 확정 뒤 버퍼를 받아쓰고, 연속 두 결과의 앞부분이 같으면 확정.
    버퍼가 8초를 넘으면 확정 지점까지 자르고, 20초 넘게 확정을 못 하면 끝 4초를 빼고 확정. 언어는 Whisper 자동 감지"""

    def __init__(self, size):
        import mlx_whisper
        self.w, self.repo, self.name = mlx_whisper, WHISPER[size], f"rolling-{size}"
        self._tr(np.zeros(SR, dtype=np.float32))

    def _tr(self, a):
        return self.w.transcribe(a, path_or_hf_repo=self.repo, language=None, word_timestamps=True,
                                 condition_on_previous_text=False, temperature=0.0, hallucination_silence_threshold=2.0)

    def reset(self):
        self.buf, self.buf_start, self.total, self.last = np.zeros(0, np.float32), 0.0, 0, 0
        self.committed, self.committed_end, self.prev = [], 0.0, []

    def _words(self):
        r = self._tr(self.buf)
        ws = []
        for s in r["segments"]:
            if s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -1.0:
                continue
            for w in s.get("words", []):
                if w["word"].strip():
                    ws.append({"start": w["start"] + self.buf_start, "end": w["end"] + self.buf_start, "word": w["word"]})
        return [w for w in ws if w["end"] > self.committed_end + 0.05]

    def _state(self):
        c = "".join(w["word"] for w in self.committed)
        return c, c + "".join(w["word"] for w in self.prev)

    def push(self, x):
        self.buf = np.concatenate([self.buf, x])
        self.total += len(x)
        if self.total - self.last < 2 * SR or len(self.buf) < 0.3 * SR:
            return self._state()
        self.last = self.total
        ws = self._words()
        n = 0
        norm = lambda s: "".join(ch for ch in s.lower() if ch.isalnum())
        while n < min(len(ws), len(self.prev)) and norm(ws[n]["word"]) == norm(self.prev[n]["word"]):
            n += 1
        if n == 0 and len(self.buf) / SR > 20:
            limit = self.buf_start + len(self.buf) / SR - 4
            n = sum(1 for w in ws if w["end"] < limit)
        self.committed += ws[:n]
        if n:
            self.committed_end = ws[n - 1]["end"]
        self.prev = ws[n:]
        if len(self.buf) / SR > 8 and self.committed_end > self.buf_start:
            cut = int((self.committed_end - self.buf_start) * SR)
            self.buf, self.buf_start = self.buf[cut:], self.buf_start + cut / SR
        elif not ws and len(self.buf) / SR > 8:
            self.buf, self.buf_start = self.buf[-SR:], self.buf_start + (len(self.buf) - SR) / SR
        return self._state()

    def finish(self):
        if len(self.buf) >= 0.3 * SR:
            self.committed += self._words()
        self.prev = []
        return self._state()


class Voxtral:
    def __init__(self, delay_ms):
        from mlx_audio.stt.utils import load_model
        self.model = load_model("mlx-community/Voxtral-Mini-4B-Realtime-2602-4bit")
        self.delay, self.name = delay_ms, f"voxtral-{delay_ms}"
        self.reset()
        self.push(np.zeros(SR, np.float32))  # 데우기

    def reset(self):
        self.sess = self.model.create_streaming_session(transcription_delay_ms=self.delay)
        self.text = ""

    def _drain(self):
        while True:
            d = self.sess.step(max_decode_tokens=32)
            if not d:
                return
            self.text += "".join(d)

    def push(self, x):
        self.sess.feed(x)
        self._drain()
        return self.text, self.text

    def finish(self):
        self.sess.close()
        while not self.sess.done:
            self.text += "".join(self.sess.step(max_decode_tokens=64))
        return self.text, self.text


class Utterance:
    """소리 크기로 말소리/쉼을 나누고(잡음 바닥의 1.8배), 0.5초 쉬면 그 발화를 한 번 받아써 확정한다 (임시 글 없음)"""

    def __init__(self, kind):
        from mlx_audio.stt.utils import load_model
        self.kind, self.name = kind, kind
        repo = {"sensevoice": "mlx-community/SenseVoiceSmall", "qwen3asr": "mlx-community/Qwen3-ASR-0.6B-8bit"}[kind]
        self.model = load_model(repo)
        self._tr(np.zeros(SR, np.float32))
        self.reset()

    def _tr(self, a):
        r = self.model.generate(a) if self.kind == "qwen3asr" else self.model.generate(a, language="auto", use_itn=True)
        return (r.text if hasattr(r, "text") else str(r)).strip()

    def reset(self):
        self.text, self.rms, self.seg, self.pos, self.audio = "", [], None, 0, np.zeros(0, np.float32)
        self.last_voice = 0

    def push(self, x):
        self.audio = np.concatenate([self.audio, x])
        r = float(np.sqrt(np.mean(x ** 2)))
        self.rms = (self.rms + [r])[-300:]
        floor = float(np.percentile(self.rms, 10)) if len(self.rms) >= 10 else 0.001
        self.pos += len(x)
        if r > max(0.001, floor * 1.8):
            if self.seg is None:
                self.seg = max(0, self.pos - len(x) - int(0.3 * SR))
            self.last_voice = self.pos
        elif self.seg is not None and self.pos - self.last_voice >= 0.5 * SR:
            if self.last_voice - self.seg >= 0.3 * SR:
                self.text = (self.text + " " + self._tr(self.audio[self.seg:self.last_voice + int(0.2 * SR)])).strip()
            self.seg = None
        return self.text, self.text

    def finish(self):
        if self.seg is not None:
            self.text = (self.text + " " + self._tr(self.audio[self.seg:])).strip()
        return self.text, self.text


class WLK:
    """WhisperLiveKit의 온라인 처리기(insert_audio_chunk → process_iter)를 그대로 쓴다"""

    def __init__(self, name):
        from whisperlivekit.core import TranscriptionEngine, online_factory
        self.name, self.factory = name, online_factory
        if name == "wlk-voxtral":
            kw = dict(backend="voxtral-mlx")
        else:
            from whisperlivekit.simul_whisper import backend as B
            orig = B.SimulStreamingASR.__init__

            def full_mlx(obj, *a, **k):  # PyTorch 디코더 대신 MLX 전체 (설정 항목이 없어 직접 켠다)
                obj.use_full_mlx = True
                orig(obj, *a, **k)
            B.SimulStreamingASR.__init__ = full_mlx
            kw = dict(backend="mlx-whisper", backend_policy="simulstreaming",
                      model_size={"turbo": "large-v3-turbo", "small": "small", "base": "base"}[name.split("-")[-1]])
        self.eng = TranscriptionEngine(lan="auto", pcm_input=True, vac=False, **kw)
        self.cfg = getattr(self.eng, "config", None) or getattr(self.eng, "args", None)
        self.reset()
        self.push(np.zeros(SR, np.float32))
        self.reset()

    def reset(self):
        self.p = self.factory(self.cfg, self.eng.asr)
        self.text, self.pos = "", 0

    def _buf(self):
        try:
            b = self.p.get_buffer()
            return getattr(b, "text", "") or ""
        except Exception:
            return ""

    def push(self, x):
        self.pos += len(x)
        self.p.insert_audio_chunk(x, self.pos / SR)
        toks, _ = self.p.process_iter()
        self.text += "".join(t.text for t in toks)
        return self.text, self.text + self._buf()

    def finish(self):
        r = self.p.finish() if hasattr(self.p, "finish") else self.p.process_iter(is_last=True)
        toks = r[0] if isinstance(r, tuple) else r
        self.text += "".join(t.text for t in toks)
        return self.text, self.text


def make(name):
    if name.startswith("wlk-"):
        return WLK(name)
    if name.startswith("rolling-"):
        return Rolling(name.split("-", 1)[1])
    if name.startswith("voxtral-"):
        return Voxtral(int(name.split("-", 1)[1]))
    return Utterance(name)


def run(engine, audio, turns):
    engine.reset()
    clock, timeline, busy = 0.0, [], 0.0
    ru0 = resource.getrusage(resource.RUSAGE_SELF)
    last = None
    n = len(audio) // CHUNK + (1 if len(audio) % CHUNK else 0)
    i = 0
    while i <= n:
        if i < n:
            # 지금까지 도착한 조각(계산이 밀렸으면 여러 개)을 모아 넣는다. 최소 한 조각
            j = i + 1
            while j < n and min(len(audio), (j + 1) * CHUNK) / SR <= clock:
                j += 1
            arrive = min(len(audio), j * CHUNK) / SR
            x = audio[i * CHUNK:j * CHUNK]
        else:
            j, arrive, x = n + 1, len(audio) / SR, None
        start = max(clock, arrive)
        t0 = time.perf_counter()
        st = engine.push(x) if x is not None else engine.finish()
        dt = time.perf_counter() - t0
        busy += dt
        clock = start + dt
        if st != last:
            timeline.append((round(clock, 3), st[0], st[1]))
            last = st
        i = j
    ru1 = resource.getrusage(resource.RUSAGE_SELF)
    dur = len(audio) / SR
    m = evaluate(timeline, turns)
    m.update({"엔진": engine.name, "계산시간_비율": round(busy / dur, 3), "끝난뒤_밀림_초": round(clock - dur, 2),
              "CPU_비율": round((ru1.ru_utime + ru1.ru_stime - ru0.ru_utime - ru0.ru_stime) / dur, 2)})
    return m, timeline


def main():
    argv = sys.argv[1:]
    out = None
    if "--out" in argv:
        i = argv.index("--out"); out = argv[i + 1]; del argv[i:i + 2]
    wav, ref, names = argv[0], argv[1], argv[2:]
    audio, _ = sf.read(wav, dtype="float32")
    turns = json.load(open(ref, encoding="utf-8"))
    results = []
    for nm in names:
        eng = make(nm)
        m, tl = run(eng, audio, turns)
        m["final"] = tl[-1][1] if tl else ""
        results.append({**m, "timeline": tl})
        print(json.dumps({k: v for k, v in m.items() if k != "final"}, ensure_ascii=False), flush=True)
        del eng
    if out:
        json.dump({"wav": wav, "results": results}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
