"""voice-notes 추론 워커 (macOS 네이티브 실행, Apple Silicon GPU 사용).

Docker 컨테이너는 Mac GPU(Metal)에 접근할 수 없어서, 모델 추론만 이 프로세스가 맡는다.
상태를 저장하지 않는다: 오디오를 받아 결과만 돌려준다. 저장/재시도/요약/스트리밍 세션은 웹 서버(컨테이너) 몫.
"""
import asyncio
import base64
import http.client
import io
import itertools
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import CancelledError, Future
from difflib import SequenceMatcher
from pathlib import Path

import mlx_whisper
import mlx.core as mx
import numpy as np
from mlx_whisper.tokenizer import get_tokenizer
from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
from mlx_whisper.transcribe import ModelHolder
import soundfile as sf
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from worker import apple_live, cancel, cli_llm, ollama_chat
from worker import diarize as dz
from worker import hallucination
from worker import mt

MODEL = os.environ.get("WORKER_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
MODELS_DIR = Path(__file__).resolve().parent.parent / "data" / "worker" / "models"

app = FastAPI(title="voice-notes-worker")


class Activity:
    """하고 있는 요청의 수. 웹 서버가 다 쓴 워커를 끌 때 묻는다 (GET /busy)"""
    doing = 0

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in ("/busy", "/health"):
            return await self.app(scope, receive, send)
        Activity.doing += 1
        try:
            await self.app(scope, receive, send)
        finally:
            Activity.doing -= 1


app.add_middleware(Activity)
app.include_router(cli_llm.router)  # 이 맥의 claude·codex 명령 (요약)


class GpuQueue:
    """GPU 작업을 전용 스레드 하나에서 우선순위 순으로 실행한다.

    GPU는 하나라 동시에 하나씩만 돌리고, MLX는 GPU 스트림이 스레드별로 잡혀서 모델 로드와 추론을
    같은 스레드에서 해야 한다. 실시간 스트리밍(live)은 녹음 후 정밀 처리(batch)보다 먼저 꺼낸다.
    실시간 때문에 이미 실행 중인 batch 작업을 끊지는 않는다. 사용자가 [중지]를 누르면 멈춘다 (worker/cancel.py).
    """
    PRIORITY = {"live": 0, "batch": 1}

    def __init__(self):
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self.last_live = 0.0  # 마지막 실시간 작업이 들어온 때 (급하지 않은 확인은 실시간이 도는 동안 쉰다)
        threading.Thread(target=self._loop, name="gpu", daemon=True).start()

    def _loop(self):
        while True:
            _, _, fut, fn, args = self._q.get()
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as e:
                fut.set_exception(e)

    def submit(self, fn, *args, priority: str = "batch") -> Future:
        fut: Future = Future()
        if priority == "live":
            self.last_live = time.time()
        self._q.put((self.PRIORITY.get(priority, 1), next(self._seq), fut, fn, args))
        return fut


gpu = GpuQueue()
ready = False


def _warmup() -> None:
    # 첫 요청이 모델 다운로드/로드를 떠안지 않도록 기동 시 미리 올려둔다.
    mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=MODEL, language="ko")
    dz.load_encoder(str(MODELS_DIR / "ecapa"))


@app.on_event("startup")
def startup() -> None:
    global ready
    # 예전 워커가 남긴 Apple 받아쓰기 도우미를 끄고, 버려진 세션을 30초마다 정리한다
    if apple_live.kill_strays():
        print("[worker] 남아 있던 Apple 받아쓰기 도우미를 껐어요")

    def reaper():
        while True:
            time.sleep(30)
            try:
                if n := apple_live.reap_idle():
                    print(f"[worker] 버려진 Apple 받아쓰기 세션 {n}개를 닫았어요")
            except Exception as e:
                print(f"[worker] 세션 정리 실패: {e}")
    threading.Thread(target=reaper, name="apple-reaper", daemon=True).start()
    gpu.submit(_warmup).result()
    ready = True


@app.on_event("shutdown")
def shutdown() -> None:
    mt.close()
    apple_live.close_all()
    cli_llm.stop_all()


def load_audio(data: bytes, suffix: str) -> np.ndarray:
    # 16kHz 모노 wav(스트리밍 구간)는 바로 읽는다. 그 외 형식(webm 등)은 ffmpeg로 변환.
    try:
        info = sf.info(io.BytesIO(data))
        if info.samplerate == dz.SR and info.channels == 1:
            audio, _ = sf.read(io.BytesIO(data), dtype="float32")
            return audio
    except Exception:
        pass
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / ("input" + suffix)
        src.write_bytes(data)
        wav = Path(tmp) / "out.16k.wav"
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)],
                check=True, capture_output=True,
            )
        except subprocess.CalledProcessError as e:
            raise HTTPException(400, f"오디오 변환 실패: {e.stderr.decode(errors='ignore')[-300:]}")
        audio, _ = sf.read(str(wav), dtype="float32")
    return audio


CHUNK_MAX_SEC = 28.0   # 힌트를 줄 때 이 길이 이하 조각으로 나눈다 (Whisper 창이 30초)
CHUNK_SEARCH_SEC = 8.0  # 조각 끝 앞쪽 이 범위에서 가장 조용한 지점을 자를 곳으로 고른다


def _split_at_silence(audio: np.ndarray) -> list[tuple[int, int]]:
    sr, frame = dz.SR, 480  # 30ms
    if len(audio) <= CHUNK_MAX_SEC * sr:
        return [(0, len(audio))]
    n = len(audio) // frame
    rms = np.sqrt(np.mean(audio[: n * frame].reshape(n, frame) ** 2, axis=1))
    rms = np.convolve(rms, np.ones(10) / 10, mode="same")  # 300ms 평균: 단어 사이 짧은 틈보다 긴 쉼을 고른다
    bounds, pos = [], 0
    while len(audio) - pos > CHUNK_MAX_SEC * sr:
        lo = (pos + int((CHUNK_MAX_SEC - CHUNK_SEARCH_SEC) * sr)) // frame
        hi = (pos + int(CHUNK_MAX_SEC * sr)) // frame
        cut = (lo + int(np.argmin(rms[lo:hi]))) * frame
        bounds.append((pos, cut))
        pos = cut
    bounds.append((pos, len(audio)))
    return bounds


BAD_LOGPROB = -1.0       # 이보다 낮으면 모델이 자신 없이 지어낸 결과로 본다
BAD_COMPRESSION = 2.4    # 같은 말이 반복되면 압축률이 높다 (Whisper 기본 기준과 같음)
_REPEAT = re.compile(r"(.{1,4}?)\1{7,}")  # 한두 글자가 8번 이상 이어지는 반복 환각 ("염염염…")


def _bad(segments: list[dict]) -> bool:
    return any(not np.isfinite(s.get("avg_logprob", 0)) or s.get("avg_logprob", 0) < BAD_LOGPROB or s.get("compression_ratio", 0) > BAD_COMPRESSION
               or _REPEAT.search(s["text"]) for s in segments if s["text"].strip())


def _clean(segments: list[dict]) -> list[dict]:
    # 그래도 남은 반복 환각, 빈 조각, 점수가 nan인 조각("!" 같은 한 글자)은 버린다
    return [s for s in segments if s["text"].strip() and np.isfinite(s.get("avg_logprob", 0))
            and not _REPEAT.search(s["text"])]


# 사용자가 적은 제목·내용(context)을 용어집과 함께 힌트로 줄 때. Whisper는 힌트의 뒤쪽 223토큰만 보므로 그 안에 맞춘다
HINT_TOKENS = 220
CONTEXT_TOKENS = 100     # 제목·내용이 쓸 수 있는 몫. 남는 자리는 용어집이 쓴다
LEAK_MIN = 10            # 힌트와 이만큼(글자) 넘게 똑같이 이어지는 조각은 힌트가 새어 나온 것인지 확인한다
_LETTERS = re.compile(r"[^0-9a-z가-힣]+")


def _hint(glossary: str, context: str) -> str:
    """용어집 힌트 + 제목·내용. 쉼표로 나눈 항목 단위로 앞에서부터 한도까지 담는다 (용어집은 앞쪽이 중요한 용어다)"""
    if not context.strip():
        return glossary
    tok = get_tokenizer(True, num_languages=100, language="ko", task="transcribe")

    def fit(text: str, limit: int) -> str:
        out = ""
        for part in (p.strip() for p in text.split(",")):
            new = f"{out}, {part}" if out else part
            if part and len(tok.encode(" " + new)) <= limit:
                out = new
            elif part and not out:  # 첫 항목부터 길면 낱말 단위로 자른다
                for w in part.split():
                    if len(tok.encode(f" {out} {w}")) > limit:
                        break
                    out = f"{out} {w}".strip()
                break
            elif part:
                break
        return out
    ctx = fit(context, CONTEXT_TOKENS)
    room = HINT_TOKENS - len(tok.encode(" " + ctx)) - 2
    gl = fit(glossary, room)
    return ", ".join(x for x in (gl, ctx) if x)


def _copied(text: str, hint: str) -> int:
    """text와 hint에 똑같이 이어지는 가장 긴 글자 수 (띄어쓰기·부호 무시). 낱말 한두 개짜리 항목(용어, 이름) 안에서만 겹치면
    0: 용어를 힌트대로 적은 것이지 새어 나온 것이 아니다"""
    a, b = _LETTERS.sub("", text.lower()), _LETTERS.sub("", hint.lower())
    if not a or not b:
        return 0
    m = SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    same = a[m.a:m.a + m.size]
    if any(len(x.split()) <= 2 and same in _LETTERS.sub("", x.lower()) for x in hint.split(",")):
        return 0
    return m.size


def _repeated(text: str) -> int:
    """겹치지 않게 두 번 나오는 가장 긴 글자 수. 힌트가 길면 Whisper가 앞 문장을 되풀이하며 다음 말을 덮어쓰곤 한다"""
    a = _LETTERS.sub("", text.lower())
    best, prev = 0, [0] * (len(a) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(a) + 1)
        for j in range(i + 1, len(a) + 1):
            if a[i - 1] == a[j - 1]:
                cur[j] = min(prev[j - 1] + 1, j - i)
                best = max(best, cur[j])
        prev = cur
    return best


def _hint_spoiled(hinted: list[dict], audio: np.ndarray, hint: str, opts: dict) -> dict | None:
    """힌트 글이 받아쓴 글에 새어 나왔거나 같은 문장이 되풀이되면 힌트 없이 받아쓴 결과를, 아니면 None. 실제로 그 말을 했을 수도
    있으므로(제목을 읽는 등) 힌트 없이 받아써도 비슷하게 나오면 그대로 둔다"""
    def look(segs):
        return max((_copied(s["text"], hint) for s in segs), default=0), _repeated("".join(s["text"] for s in segs))
    leak, again = look(hinted)
    if max(leak, again) < LEAK_MIN:
        return None
    plain = mlx_whisper.transcribe(audio, **opts)
    leak2, again2 = look(plain["segments"])
    return plain if (leak >= LEAK_MIN and leak2 < leak / 2) or (again >= LEAK_MIN and again2 < again / 2) else None


LIVE_NO_FALLBACK = os.environ.get("WORKER_LIVE_NO_FALLBACK", "1") != "0"


def _transcribe(audio: np.ndarray, language: str, initial_prompt: str, words: bool, live: bool = False,
                on_chunk=None, guard: bool = False) -> dict:
    """guard: 힌트 글이 새어 나오거나 되풀이가 생기지 않았는지 조각마다 확인한다 (사용자가 적은 글을 힌트로 줄 때)"""
    opts = dict(
        path_or_hf_repo=MODEL,
        language=language,
        word_timestamps=words,
        condition_on_previous_text=False,  # 한 번 틀리면 같은 문장을 반복하는 환각이 번지는 걸 막는다
        hallucination_silence_threshold=2.0 if words else None,
    )
    if live and LIVE_NO_FALLBACK:
        # 실시간은 온도를 올려 다시 받아쓰지(fallback) 않는다. 말소리 없는 조각에서 fallback이 6번까지 돌아
        # 한 번에 5~10초 걸렸고(실제 스피커 녹음), 2초마다 다시 받아쓰는 실시간이 밀렸다. 틀린 글자는 다음 틱이 고친다
        opts["temperature"] = 0.0
    if not initial_prompt:
        r = mlx_whisper.transcribe(audio, **opts)
        r["segments"] = _clean(r["segments"])
        r["text"] = "".join(s["text"] for s in r["segments"])
        if on_chunk:
            on_chunk(len(audio) / dz.SR)
        return r
    # condition_on_previous_text=False면 Whisper는 initial_prompt를 첫 30초 창에만 쓴다.
    # 용어집 같은 힌트가 녹음 전체에 적용되도록 조용한 지점에서 직접 잘라 조각마다 힌트를 넣는다.
    # 힌트가 대화 내용과 맞지 않으면(LTE 용어집으로 다른 주제 대화를 받아쓸 때) Whisper가 엉뚱한 말을 지어내거나
    # 같은 글자를 반복하거나 구간을 통째로 빠뜨린다. 그런 조각은 힌트 없이 다시 받아쓴다.
    segments, texts, rejected, leaks = [], [], 0, 0
    for start, end in _split_at_silence(audio):
        # 힌트를 준 첫 시도는 온도 재시도(fallback) 없이 한 번만: 실패하면 어차피 힌트 없이 다시 받아쓴다
        r = mlx_whisper.transcribe(audio[start:end], initial_prompt=initial_prompt, **{**opts, "temperature": 0.0})
        if _bad(r["segments"]):
            rejected += 1
            r = mlx_whisper.transcribe(audio[start:end], **opts)
        elif guard and (plain := _hint_spoiled(r["segments"], audio[start:end], initial_prompt, opts)):
            leaks += 1
            r = plain
        r["segments"] = _clean(r["segments"])
        r["text"] = "".join(s["text"] for s in r["segments"])
        off = start / dz.SR
        for s in r["segments"]:
            s["start"] += off
            s["end"] += off
            for w in s.get("words", []):
                w["start"] += off
                w["end"] += off
            segments.append(s)
        texts.append(r["text"].strip())
        if on_chunk:
            on_chunk(end / dz.SR)
    return {"text": " ".join(t for t in texts if t), "segments": segments, "prompt_rejected": rejected, "hint_leaks": leaks}


# 정밀 처리: 말소리가 있는 구간만 받아쓴다. 조용한 사무실 녹음(9분 27초 중 말소리 41초)은 말 없는 조각마다 Whisper가
# temperature fallback을 여러 번 돌아 정밀 처리에 244초 걸렸다. Silero 기준을 낮게(0.3) 잡고 앞뒤 1초를 붙여
# 작은 말소리도 놓치지 않게 했다 (약한 잡음 세트에서 잃는 조각 0~1개, bench/results/vadskip/regions.py)
PRECISE_VAD = os.environ.get("WORKER_PRECISE_VAD", "1") != "0"
PRECISE_VAD_THRESHOLD = float(os.environ.get("WORKER_PRECISE_VAD_THRESHOLD", "0.3"))  # 낮출수록 작은 말소리도 받아씀 (대신 느려짐)
PRECISE_VAD_PAD = 1.0     # 말소리 구간 앞뒤로 붙이는 여유 (초)
PRECISE_VAD_GAP = 2.0     # 이보다 가까운 말소리 구간은 하나로 합친다 (초)
PRECISE_VAD_ALL = 0.95    # 말소리 구간이 녹음의 이만큼 이상이면 나누지 않고 전체를 받아쓴다


# 정밀 처리 진행 (job → 받아쓴 초 / 받아쓸 초). 웹 서버가 GET /progress/{job}으로 읽어 진행 막대를 그린다
PROGRESS: dict[str, dict] = {}
WAITING: dict[str, Future] = {}  # job → GPU 차례를 기다리거나 도는 작업 (POST /stop/{job})


def _progress(job: str, done: float, total: float, stage: str = "stt") -> None:
    if job:
        PROGRESS[job] = {"done": round(min(done, total), 1), "total": round(total, 1), "stage": stage,
                         "at": time.time()}


def _speech_regions(audio: np.ndarray) -> list[tuple[int, int]] | None:
    """받아쓸 구간(샘플). None이면 전체를 받아쓴다."""
    spans = hallucination.speech_spans(audio, threshold=PRECISE_VAD_THRESHOLD)
    if spans is None:
        return None
    dur = len(audio) / dz.SR
    regions: list[list[float]] = []
    for a, b in spans:
        a, b = max(0.0, a - PRECISE_VAD_PAD), min(dur, b + PRECISE_VAD_PAD)
        if regions and a - regions[-1][1] < PRECISE_VAD_GAP:
            regions[-1][1] = max(regions[-1][1], b)
        else:
            regions.append([a, b])
    if sum(b - a for a, b in regions) >= PRECISE_VAD_ALL * dur:
        return None
    return [(int(a * dz.SR), int(b * dz.SR)) for a, b in regions]


def _transcribe_speech(audio: np.ndarray, language: str, initial_prompt: str, words: bool, job: str = "",
                       guard: bool = False) -> dict:
    """말소리 구간마다 _transcribe를 돌리고 시간을 원래 녹음 기준으로 되돌려 합친다."""
    regions = _speech_regions(audio) if PRECISE_VAD else None
    if regions is None:
        total = len(audio) / dz.SR
        _progress(job, 0.0, total)
        r = _transcribe(audio, language, initial_prompt, words, on_chunk=lambda t: _progress(job, t, total), guard=guard)
        r["vad_regions"] = None
        return r
    segments, texts, rejected, leaks = [], [], 0, 0
    total, base = sum(e - s for s, e in regions) / dz.SR, 0.0
    _progress(job, 0.0, total)
    for start, end in regions:
        r = _transcribe(audio[start:end], language, initial_prompt, words,
                        on_chunk=lambda t, b=base: _progress(job, b + t, total), guard=guard)
        base += (end - start) / dz.SR
        off = start / dz.SR
        for seg in r["segments"]:
            seg["start"] += off
            seg["end"] += off
            for w in seg.get("words", []):
                w["start"] += off
                w["end"] += off
            segments.append(seg)
        texts.append(r["text"].strip())
        rejected += r.get("prompt_rejected", 0)
        leaks += r.get("hint_leaks", 0)
    return {"text": " ".join(t for t in texts if t), "segments": segments, "prompt_rejected": rejected, "hint_leaks": leaks,
            "vad_regions": [[round(a / dz.SR, 2), round(b / dz.SR, 2)] for a, b in regions]}


# 언어 자동 감지(실시간 번역 녹음): 후보 언어(예: ko, en) 안에서만 고른다. Whisper 감지를 그대로 쓰면 짧은 조각에서
# 일본어·중국어 등으로 튀었다. 짧은 소리는 감지가 흔들려서, 감지할 소리가 LANG_MIN_SEC보다 짧으면 직전 언어를 이어받고,
# 다른 언어로 바꾸는 것은 그 언어 확률(후보끼리 정규화)이 lang_switch 이상일 때만 한다
LANG_MIN_SEC = 1.0


def _pick_language(audio: np.ndarray, cands: list[str], prev: str, start_sec: float, switch: float) -> tuple[str, dict | None]:
    cancel.check()
    prev = prev if prev in cands else ""
    seg = audio[int(max(0.0, start_sec) * dz.SR):][-N_SAMPLES:]
    if len(seg) < LANG_MIN_SEC * dz.SR:
        return prev or cands[0], None
    model = ModelHolder.get_model(MODEL, mx.float16)
    mel = pad_or_trim(log_mel_spectrogram(seg, n_mels=model.dims.n_mels), N_FRAMES, axis=-2).astype(mx.float16)
    _, probs = model.detect_language(mel)
    raw = {c: float(probs.get(c, 0.0)) for c in cands}
    total = sum(raw.values()) or 1.0
    p = {c: round(v / total, 3) for c, v in raw.items()}
    best = max(p, key=p.get)
    if not prev or (best != prev and p[best] >= switch):
        return best, p
    return prev, p


# 여러 언어가 섞인 녹음의 정밀 처리("다시 처리"에서 한국어+일본어 등을 골랐을 때): 말소리를 짧은 단위로 나눠 단위마다 언어를
# 감지하고, 이어진 같은 언어끼리 묶어 그 언어로 받아쓴다. 첫 후보(한국어)가 기본이고, 다른 언어는 확률이 높을 때만 고른다
# (81분 한국어 회의를 10초씩 감지했을 때 조용하거나 영어 용어가 많은 곳이 0.4~0.7로 영어로 잡혔다)
UNIT_GAP = 0.35        # 이만큼 쉬면 언어가 바뀔 수 있다고 보고 단위를 나눈다 (초)
UNIT_VAD = 0.7         # 쉼을 찾을 때 쓰는 VAD 기준. 받아쓸 구간의 기준(0.3)은 사람이 바뀌는 0.6초 쉼도 말소리로 잇는다
UNIT_QUIET = 1.5       # 0.3 기준에서는 말소리인데 0.7 기준에서 이보다 길게 비면 작은 말소리로 보고 남긴다 (초)
UNIT_MAX = 10.0        # 쉼 없이 이어지면 이 길이쯤에서 가장 조용한 곳을 자른다
LANG_SURE = {"en": 0.95}  # 첫 후보가 아닌 언어로 정하는 확률 (그 밖의 언어는 0.9)
LANG_SHORT = 2.0       # 이보다 짧은 조각은 한국어도 0.8~0.98로 튄다: 0.95 이상이고 가까이에 확실한 외국어가 있어야 한다
LANG_ALONE = 0.99      # 가까이에 없으면 이만큼 (외국어 맞장구 한마디)
LANG_NEAR = 0.5        # 바로 앞뒤 단위가 그 언어로 정해졌으면 이만큼만 넘어도 된다


def _lang_units(audio: np.ndarray) -> list[list[float]]:
    spans = hallucination.speech_spans(audio, threshold=PRECISE_VAD_THRESHOLD)
    if spans is None:  # VAD를 못 쓰면 조용한 곳에서 자른 조각을 그대로 단위로
        return [[a / dz.SR, b / dz.SR] for a, b in _split_at_silence(audio)]
    fine = hallucination.speech_spans(audio, threshold=UNIT_VAD) or []
    gaps = [(p[1], q[0]) for p, q in zip(fine, fine[1:]) if q[0] - p[1] >= UNIT_GAP]
    pieces = []
    for a, b in spans:
        for x, y in gaps:
            x, y = max(a, x), min(b, y)
            if y <= x:
                continue
            if x > a:
                pieces.append((a, x))
            if y - x > UNIT_QUIET:  # 쉼이 아니라 작게 들린 말소리일 수 있다: 버리지 않고 따로 한 단위로
                pieces.append((x, y))
            a = y
        if b > a:
            pieces.append((a, b))
    units: list[list[float]] = []
    for a, b in pieces:
        while b - a > UNIT_MAX * 1.2:  # 쉼 없이 긴 말
            lo = int((a + UNIT_MAX * 0.6) * dz.SR)
            seg = audio[lo:int((a + UNIT_MAX) * dz.SR)]
            n = len(seg) // 1600
            cut = (lo + (int(np.argmin(np.mean(seg[:n * 1600].reshape(n, 1600) ** 2, axis=1))) + 0.5) * 1600) / dz.SR
            units.append([a, cut])
            a = cut
        u = units[-1] if units else None
        # 1초도 안 되는 소리는 조금 더 쉬어도 붙인다
        gap = UNIT_GAP * 2 if u and min(u[1] - u[0], b - a) < LANG_MIN_SEC else UNIT_GAP
        if u and b - u[0] <= UNIT_MAX and a - u[1] < gap:
            u[1] = b
        else:
            units.append([a, b])
    return units


def _decide_langs(probs: list[dict | None], cands: list[str], secs: list[float]) -> list[str]:
    """단위마다 감지한 확률(너무 짧으면 None)과 길이(초)로 언어를 정한다"""
    base = cands[0]
    best = [max(p, key=p.get) if p else None for p in probs]
    out = [b if b and (b == base or (sec >= LANG_SHORT and p[b] >= LANG_SURE.get(b, 0.9))) else None
           for b, p, sec in zip(best, probs, secs)]
    long = out[:]
    for i, b in enumerate(best):
        if b and out[i] is None and secs[i] < LANG_SHORT and probs[i][b] >= (0.95 if b in long[max(0, i - 4):i + 5] else LANG_ALONE):
            out[i] = b
    sure = out[:]
    for i, b in enumerate(best):
        if out[i] is None:
            near = [sure[j] for j in (i - 1, i + 1) if 0 <= j < len(sure)]
            if b is None:  # 짧은 소리: 앞뒤가 같은 언어면 그 언어, 아니면 앞 언어
                out[i] = next((x for x in near if x), base)
            else:
                out[i] = b if b in near and probs[i][b] >= LANG_NEAR else base
    return out


def _transcribe_multi(audio: np.ndarray, cands: list[str], initial_prompt: str, words: bool, job: str = "",
                      guard: bool = False) -> dict:
    units = _lang_units(audio)
    dur = len(audio) / dz.SR
    speech = sum(b - a for a, b in units) or 0.1
    # 진행 막대: 감지가 앞의 절반쯤, 받아쓰기가 나머지 절반쯤 걸린다
    _progress(job, 0.0, speech)
    probs, done = [], 0.0
    for a, b in units:
        probs.append(_pick_language(audio[int(a * dz.SR):int(b * dz.SR)], cands, "", 0.0, 0.0)[1])
        done += b - a
        _progress(job, done / 2, speech)
    langs = _decide_langs(probs, cands, [b - a for a, b in units])
    regions: list[list] = []  # [시작, 끝, 언어]
    for (a, b), lg in zip(units, langs):
        if regions and regions[-1][2] == lg and a - regions[-1][1] < PRECISE_VAD_GAP + 2 * PRECISE_VAD_PAD:
            regions[-1][1] = b
        else:
            regions.append([a, b, lg])
    segments, texts, rejected, leaks, done, used = [], [], 0, 0, 0.0, []
    for i, (a, b, lg) in enumerate(regions):
        # 앞뒤 여유는 옆 구간과의 쉼 절반까지만 (옆 사람의 다른 언어 말을 물고 오지 않게)
        lo = max(0.0, a - PRECISE_VAD_PAD, (regions[i - 1][1] + a) / 2 if i else 0.0)
        hi = min(dur, b + PRECISE_VAD_PAD, (b + regions[i + 1][0]) / 2 if i + 1 < len(regions) else dur)
        # 용어집 힌트는 한국어에만: 한글·영문 힌트를 주면 다른 언어 말을 한국어로 적으려 한다
        r = _transcribe(audio[int(lo * dz.SR):int(hi * dz.SR)], lg, initial_prompt if lg == "ko" else "", words,
                        on_chunk=lambda t, base=done: _progress(job, (speech + base + t) / 2, speech))
        done += b - a
        for s in r["segments"]:
            s["start"] += lo
            s["end"] += lo
            s["lang"] = lg
            for w in s.get("words", []):
                w["start"] += lo
                w["end"] += lo
            segments.append(s)
        texts.append(r["text"].strip())
        rejected += r.get("prompt_rejected", 0)
        leaks += r.get("hint_leaks", 0)
        used.append([round(lo, 2), round(hi, 2), lg])
    return {"text": " ".join(t for t in texts if t), "segments": segments, "prompt_rejected": rejected, "hint_leaks": leaks,
            "vad_regions": [u[:2] for u in used], "lang_regions": used,
            "lang_units": [[round(a, 2), round(b, 2), lg, p] for (a, b), lg, p in zip(units, langs, probs)]}


def _run(audio: np.ndarray, language: str, initial_prompt: str, word_timestamps: bool,
         diarize: bool, num_speakers: int, spk_threshold: float, live: bool = False, vad_gain: float = 0.0,
         job: str = "", lang_opts: dict | None = None, context: str = "") -> dict:
    """context: 사용자가 적은 제목·내용 (쉼표로 나눈 항목). 정밀 처리의 한국어 조각에만 용어집과 함께 힌트로 준다"""
    guard = bool(context.strip())
    if guard:
        initial_prompt = _hint(initial_prompt, context)
    t0 = time.perf_counter()
    lang_probs = None
    multi = language == "multi"
    if multi:
        cands = (lang_opts or {}).get("cands") or ["ko"]
        result = _transcribe_multi(audio, cands, initial_prompt, word_timestamps or diarize, job, guard)
    elif language == "auto":
        o = lang_opts or {}
        language, lang_probs = _pick_language(audio, o.get("cands") or ["ko", "en"], o.get("prev", ""),
                                              o.get("from", 0.0), o.get("switch", 0.75))
    if multi:
        pass
    elif live:
        result = _transcribe(audio, language, initial_prompt, word_timestamps or diarize, live)
    else:
        result = _transcribe_speech(audio, language, initial_prompt, word_timestamps or diarize, job, guard)
    stt_sec = time.perf_counter() - t0
    # 무음에서 지어낸 조각("다음 영상에서 만나요" 등)을 버린다. 화자 구분 전에 버려야 그 조각이 새 화자가 되지 않는다
    speech: list = []
    result["segments"], dropped = hallucination.filter_segments(audio, result["segments"], vad_gain, speech)
    if dropped:
        result["text"] = " ".join(s["text"].strip() for s in result["segments"])

    segments = [
        {
            "start": round(s["start"], 3),
            "end": round(s["end"], 3),
            "text": s["text"].strip(),
            # 무음/잡음 구간 환각을 거르는 데 쓴다 (스트리밍 쪽에서 판단)
            "no_speech_prob": round(float(s.get("no_speech_prob", 0.0)), 3),
            "avg_logprob": round(float(s.get("avg_logprob", 0.0)), 3),
            "words": [
                {"start": round(w["start"], 3), "end": round(w["end"], 3), "word": w["word"],
                 # 낱말 확신도 (화면의 "이상한 부분" 표시용)
                 **({"p": round(float(w["probability"]), 2)} if "probability" in w else {}),
                 **({"lang": s["lang"]} if "lang" in s else {})}
                for w in s.get("words", [])
            ],
            **({"lang": s["lang"]} if "lang" in s else {}),
        }
        for s in result["segments"]
    ]
    out = {"text": result["text"].strip(), "segments": segments, "timing": {"stt": round(stt_sec, 3)},
           "prompt_rejected": result.get("prompt_rejected", 0),  # 힌트가 맞지 않아 힌트 없이 다시 받아쓴 조각 수
           **({"hint": initial_prompt, "hint_leaks": result.get("hint_leaks", 0)} if guard else {}),  # 힌트 글이 새어 나오거나 같은 문장이 되풀이돼 다시 받아쓴 조각 수
           "hallucinations": dropped,
           "vad_regions": result.get("vad_regions"),
           "language": language, "language_probs": lang_probs}  # 정밀 처리에서 받아쓴 말소리 구간 (None이면 전체)  # 지어낸 것으로 보고 버린 조각 (되짚어 볼 수 있게 남긴다)
    if multi:
        out.update(languages=cands, lang_regions=result["lang_regions"], lang_units=result["lang_units"])
    if diarize:
        if speech:
            out["speech"] = [[round(a, 2), round(b, 2)] for a, b in speech]  # 말소리 구간 (화면의 "말소리는 있는데 글자가 없는 곳")
        if job and job in PROGRESS:
            PROGRESS[job]["stage"] = "diarize"
        t1 = time.perf_counter()
        # voices/words는 녹음 후 화자 수를 바꿀 때(/regroup) 다시 받아쓰지 않고 화자만 다시 묶는 데 쓴다
        out.update(dz.diarize_full(audio, segments, num_speakers, spk_threshold or None))
        out["speakers"] = len({ln["speaker"] for ln in out["lines"]})
        out["timing"]["diarize"] = round(time.perf_counter() - t1, 3)
    return out


@app.get("/health")
def health():
    return {"ok": ready, "model": MODEL, "diarization": dz.MODEL, "device": dz.device(), "draft_mt": mt.current()}


@app.get("/busy")
def busy():
    """지금 꺼도 되나: 하는 일이 있는지"""
    return {"busy": bool(Activity.doing or WAITING or apple_live.SESSIONS or cli_llm.RUNNING)}


@app.post("/transcribe")
def transcribe(
    audio: UploadFile = File(...),
    language: str = Form("ko"),
    initial_prompt: str = Form(""),
    context: str = Form(""),            # 사용자가 적은 제목·내용. 용어집(initial_prompt)과 함께 토큰 한도 안에서 힌트로 쓴다
    word_timestamps: bool = Form(False),
    diarize: bool = Form(False),
    num_speakers: int = Form(0),        # 0이면 자동 추정
    tail_seconds: float = Form(0.0),    # >0이면 끝부분만 전사
    spk_threshold: float = Form(0.0),   # 화자 군집 기준값 (0이면 기본값). 튜닝용
    priority: str = Form("batch"),      # live(실시간 스트리밍) | batch(녹음 후 처리)
    vad_gain: float = Form(0.0),        # 실시간: 녹음 전체 음량으로 정한 VAD 소리 키우기 배수 (0이면 이 오디오에서 잰다)
    job: str = Form(""),                # 정밀 처리 진행을 GET /progress/{job}으로 알려 줄 이름 (보통 녹음 id)
    languages: str = Form("ko,en"),     # language=auto|multi: 고를 후보 언어 (쉼표로). multi는 말소리 단위마다 언어를 감지
    lang_prev: str = Form(""),          # language=auto: 직전 언어. 감지할 소리가 짧거나 확신이 낮으면 이어받는다
    lang_from: float = Form(0.0),       # language=auto: 이 시각(초)부터 끝까지의 소리로 감지 (아직 확정 안 된 부분)
    lang_switch: float = Form(0.75),    # language=auto: 직전 언어에서 바꾸려면 필요한 확률
):
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    samples = load_audio(audio.file.read(), Path(audio.filename or "").suffix)
    if tail_seconds > 0:
        samples = samples[-int(tail_seconds * dz.SR):]

    started = time.perf_counter()
    if job:
        PROGRESS[job] = {"done": 0.0, "total": round(len(samples) / dz.SR, 1), "stage": "queued", "at": time.time()}
    try:
        lang_opts = {"cands": [c.strip() for c in languages.split(",") if c.strip()], "prev": lang_prev,
                     "from": lang_from, "switch": lang_switch} if language in ("auto", "multi") else None
        fut = gpu.submit(cancel.run, job, _run, samples, language, initial_prompt, word_timestamps, diarize, num_speakers,
                         spk_threshold, priority == "live", vad_gain, job, lang_opts, context, priority=priority)
        if job:
            WAITING[job] = fut
            if cancel.stopped(job):  # 소리를 읽는 동안 멈추라고 했다
                fut.cancel()
        out = fut.result()
    except (cancel.Cancelled, CancelledError):
        raise HTTPException(409, {"code": "stopped", "message": "멈췄어요"})
    finally:
        PROGRESS.pop(job, None)
        WAITING.pop(job, None)
    out["duration"] = round(len(samples) / dz.SR, 3)
    out["elapsed"] = round(time.perf_counter() - started, 3)
    return out


class ClusterRequest(BaseModel):
    embeddings: list[list[float]]
    num_speakers: int = 0
    threshold: float = 0.0


@app.post("/cluster")
def cluster(req: ClusterRequest):
    """발화 임베딩들을 정밀 처리와 같은 방식으로 다시 묶는다 (실시간 화자 번호 보정용). CPU라 GPU 큐를 거치지 않는다."""
    if not req.embeddings:
        return {"labels": []}
    embs = np.asarray(req.embeddings, dtype=np.float32)
    embs /= np.linalg.norm(embs, axis=1, keepdims=True)
    labels = dz.cluster_utterances(embs, req.num_speakers, req.threshold or dz.THRESHOLD)
    return {"labels": [int(x) for x in labels]}


# ---------- 로컬 LLM(Ollama) 대리 호출 ----------
# 실시간 번역은 Ollama(gemma4)를 쓰는데, Ollama도 Whisper와 같은 GPU를 쓴다. 웹 서버가 Ollama를 직접 부르면 실시간
# 받아쓰기와 GPU를 동시에 나눠 써서 둘 다 느려지므로, 여기서 GPU 큐에 넣어 한 번에 하나씩 돌린다. 실시간 받아쓰기(live)가
# 기다리고 있으면 그쪽을 먼저 꺼낸다 (이미 돌고 있는 번역 하나는 끝까지 기다린다)
OLLAMA_URL = os.environ.get("WORKER_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


class LlmRequest(BaseModel):
    payload: dict            # Ollama /api/chat 요청 본문 그대로
    priority: str = "batch"
    url: str | None = None   # 설정 화면에서 Ollama 주소를 바꿨을 때만. 없으면 OLLAMA_URL
    queue: bool = True       # False면 GPU 큐를 거치지 않고 바로 부른다 (Whisper와 GPU를 동시에 나눠 씀)


@app.post("/llm")
async def llm(req: LlmRequest, request: Request):
    base = (req.url or OLLAMA_URL).rstrip("/")
    if not re.fullmatch(r"https?://[\w.\-\[\]:]+", base):
        raise HTTPException(400, "Ollama 주소가 올바르지 않아요")
    call = ollama_chat.Call(base, req.payload)
    queued = time.perf_counter()
    fut = asyncio.wrap_future(gpu.submit(call.run, priority=req.priority)) if req.queue else asyncio.ensure_future(asyncio.to_thread(call.run))
    try:
        got = await ollama_chat.follow(call, fut, request)
    except (OSError, http.client.HTTPException) as e:
        raise HTTPException(502, f"Ollama에 연결할 수 없어요: {e}")
    if got is None:
        raise HTTPException(499, "부른 쪽이 끊었어요")
    status, text, took = got
    if status != 200:
        raise HTTPException(502, f"Ollama 오류 {status}: {text[:200]}")
    out = json.loads(text)
    # wait: GPU 차례를 기다린 시간, run: Ollama가 실제로 걸린 시간 (번역 지연 측정용)
    out["_timing"] = {"wait": round(time.perf_counter() - queued - took, 3), "run": round(took, 3)}
    return out


class RegroupRequest(BaseModel):
    voices: list[dict]   # [{"mean": [...192], "count": n}] (/transcribe 결과의 voices)
    words: list[dict]    # [{"start", "end", "word", "voice"}] (/transcribe 결과의 words)
    num_speakers: int = 0


@app.post("/regroup")
def regroup(req: RegroupRequest):
    """녹음 후 화자 수를 바꿀 때: 저장된 목소리 묶음을 그 인원수로 다시 묶어 발화 줄을 만든다. CPU라 GPU 큐를 거치지 않는다."""
    if req.words and any(not 0 <= w.get("voice", -1) < len(req.voices) for w in req.words):
        raise HTTPException(400, "단어의 목소리 번호가 voices 범위를 벗어났어요")
    lines = dz.regroup(req.voices, req.words, req.num_speakers)
    return {"lines": lines, "speakers": len({ln["speaker"] for ln in lines})}


# ---------- 회색 임시 글자용 Zipformer (CPU) ----------
# 실시간 utterance 방식에서 말하는 도중에도 글자를 보여 주려고 쓴다 (STREAM_MODE=hybrid).
# 한국어 전용이라 영어 용어를 한글로 적지만(웹 서버가 용어집으로 고친다) CPU 하나로 실시간보다 훨씬 빠르다.
# 스트리밍 모델이라 세션마다 상태(stream)를 들고 있는다. 이 워커에서 유일하게 상태가 있는 부분이다.
ZIP_DIR = Path(os.environ.get("WORKER_ZIPFORMER_DIR",
                              Path(__file__).resolve().parent.parent / "bench" / "downloads" / "zipformer-kangkyu"))
ZIP_VARIANT = os.environ.get("WORKER_ZIPFORMER_VARIANT", "chunk-32")
_zip = None
_zip_streams: dict[str, object] = {}
_zip_lock = threading.Lock()


def _zip_recognizer():
    global _zip
    if _zip is None:
        import sherpa_onnx
        f = lambda n: str(sorted(ZIP_DIR.glob(f"{n}*{ZIP_VARIANT}*.onnx"))[0])
        _zip = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(ZIP_DIR / "tokens.txt"), encoder=f("encoder"), decoder=f("decoder"), joiner=f("joiner"),
            num_threads=2, sample_rate=dz.SR, feature_dim=80, decoding_method="greedy_search")
    return _zip


@app.post("/partial")
def partial(sid: str = Form(...), audio: UploadFile = File(...), reset: bool = Form(False)):
    """세션 sid의 Zipformer 스트림에 오디오를 이어 넣고 지금까지의 임시 글자를 돌려준다. reset이면 새로 시작한다."""
    samples = load_audio(audio.file.read(), ".wav")
    with _zip_lock:
        rec = _zip_recognizer()
        if reset or sid not in _zip_streams:
            _zip_streams[sid] = rec.create_stream()
        s = _zip_streams[sid]
        if len(samples):
            s.accept_waveform(dz.SR, samples)
        while rec.is_ready(s):
            rec.decode_stream(s)
        return {"text": rec.get_result(s).strip()}


@app.delete("/partial/{sid}")
def partial_end(sid: str):
    with _zip_lock:
        _zip_streams.pop(sid, None)
    return {"ok": True}


DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _data_path(rel: str) -> Path:
    """서버가 넘긴 data/ 안 상대 경로 (컨테이너와 같은 폴더를 본다). data/ 밖은 거절"""
    p = (DATA_DIR / rel).resolve()
    if not p.is_relative_to(DATA_DIR.resolve()):
        raise HTTPException(400, "data 폴더 밖 경로")
    return p


@app.post("/convert")
def convert(src: str = Form(...), dst: str = Form(...)):
    """올린 녹음·동영상·음원 파일(src)에서 소리만 뽑아 16kHz 모노 wav(dst)로 바꾼다. 컨테이너에는 ffmpeg가 없어 여기서 한다.
    큰 파일도 메모리에 올리지 않게 data/ 안 경로로 주고받는다"""
    s, d = _data_path(src), _data_path(dst)
    if not s.exists():
        raise HTTPException(404, "올린 파일이 없어요")
    d.parent.mkdir(parents=True, exist_ok=True)
    tmp = d.with_suffix(".tmp.wav")
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(s), "-map", "0:a:0?", "-vn", "-ar", "16000", "-ac", "1",
                        "-c:a", "pcm_s16le", str(tmp)], capture_output=True)
    err = r.stderr.decode(errors="ignore")
    if r.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        if "does not contain any stream" in err or "Output file is empty" in err or "matches no streams" in err:
            raise HTTPException(422, "이 파일에는 소리 트랙이 없어요")
        # 화면에는 짧은 이유만 보이고(경로가 드러나지 않게), ffmpeg 오류 전문은 워커 로그에 남긴다
        print(f"[convert] {s.name} 변환 실패: {err.strip()[-500:]}")
        raise HTTPException(422, "이 파일을 열 수 없어요 (지원하지 않는 형식이거나 손상된 파일)")
    try:
        info = sf.info(str(tmp))
    except Exception:
        tmp.unlink(missing_ok=True)
        raise HTTPException(422, "이 파일에는 소리 트랙이 없어요")
    if info.frames < dz.SR // 2:
        tmp.unlink(missing_ok=True)
        raise HTTPException(422, "소리 길이가 0.5초보다 짧거나 길이를 알 수 없어요")
    tmp.replace(d)
    return {"duration": round(info.frames / info.samplerate, 3)}


@app.post("/stop/{job}")
def stop_job(job: str, request: Request):
    """정밀 처리를 멈춘다. 차례를 기다리던 것은 바로 빠지고, 도는 것은 지금 조각(길어야 몇 초)까지 하고 빠져나온다"""
    cli_llm._guard(request)
    cancel.stop(job)
    fut = WAITING.get(job)
    return {"ok": True, "running": bool(fut and not fut.cancel())}


@app.get("/progress/{job}")
def progress(job: str):
    """정밀 처리 진행. stage: queued(GPU 차례 기다림) | stt(받아쓰는 중, done/total 초) | diarize(화자 나누는 중)
    | voices(등록한 목소리와 견줄 특징을 뽑는 중, done/total 창)"""
    p = PROGRESS.get(job)
    if p is None:
        raise HTTPException(404, "진행 중인 작업이 없어요")
    return p


@app.post("/vad")
def vad(audio: UploadFile = File(...), gain: float = Form(0.0), threshold: float = Form(0.5)):
    """말소리 구간(초). 실시간이 받아쓰기 전에 새 소리에 말이 있는지 본다 (Silero, CPU라 GPU 큐를 거치지 않음).
    gain은 /transcribe의 vad_gain과 같다 (0이면 이 오디오에서 잰다). 모델을 못 쓰면 spans가 null."""
    samples = load_audio(audio.file.read(), ".wav")
    spans = hallucination.speech_spans(samples, gain, threshold)
    return {"spans": None if spans is None else [[round(a, 3), round(b, 3)] for a, b in spans]}


@app.post("/mt")
def draft_mt(text: str = Form(...), src: str = Form(...), dst: str = Form(...)):
    """초벌 번역 (Apple 번역, 안 되면 CPU 번역 모델. GPU 큐를 거치지 않음). 쓸 것이 없거나 꺼져 있으면 503, 이 문장만 안 되면 502"""
    if not mt.available():
        raise HTTPException(503, f"초벌 번역 모델이 없어요 ({mt.NAME})")
    t0 = time.perf_counter()
    try:
        out, name = mt.translate(text, src, dst)
    except mt.Failed as e:
        raise HTTPException(502, str(e))
    return {"text": out, "model": name, "elapsed": round(time.perf_counter() - t0, 3)}


@app.post("/mt/warm")
def warm_mt(pairs: str = Form(...)):
    """번역 녹음을 시작할 때: 쓸 언어쌍("ja>ko,ko>ja")의 Apple 번역을 미리 한 번 해 첫 초벌이 늦지 않게 한다"""
    return mt.warm([(a, b) for a, _, b in (p.partition(">") for p in pairs.split(",")) if a and b])


@app.post("/lang")
def lang(audio: UploadFile = File(...), languages: str = Form("ko,en"), prev: str = Form(""), switch: float = Form(0.75),
         priority: str = Form("live")):
    """이 소리가 후보 언어 중 무엇인지 (실시간 번역 녹음: 쉼 뒤에 새로 시작한 말소리마다). Whisper 인코더를 한 번 돌린다.
    소리가 짧거나(1초 미만) 다른 언어 확률이 switch보다 낮으면 prev를 돌려준다. probs는 후보끼리 정규화한 확률 (짧으면 null)"""
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    samples = load_audio(audio.file.read(), ".wav")
    cands = [c.strip() for c in languages.split(",") if c.strip()]
    t0 = time.perf_counter()
    language, probs = gpu.submit(_pick_language, samples, cands, prev, 0.0, switch, priority=priority).result()
    return {"language": language, "probs": probs, "elapsed": round(time.perf_counter() - t0, 3)}


# 한국어로만 받아쓴 녹음에 외국어가 이어서 들리는지 (끝난 뒤 "언어를 바꿔 다시 처리할까요?" 제안용). 2초 이상인 말소리 조각을 녹음
# 전체에서 고르게 뽑아 감지하고, 외국어가 나온 곳은 앞뒤 조각도 본다. 기준은 실제 녹음으로 정했다: 한·일 시험 대화는 외국어 조각이 모두
# 0.99 이상, 전부 한국어인 81분 회의는 0.9 이상이 한 개도 없음, 멀리서 녹음한 43분 사무실 대화는 한국어가 영어로 0.9~0.99까지 튄 조각이
# 7개 있었지만 서로 떨어져 있었다 → 영어는 더 높게 보고, 가까이 몰려 있을 때만 외국어로 친다
CHECK_PROB = {"en": 0.95}  # 외국어로 치는 확률 (그 밖의 언어는 0.9)
CHECK_MIN_SEC = 2.0    # 이보다 짧은 조각은 보지 않는다
CHECK_UNITS = 80       # 고르게 뽑는 조각 수
CHECK_NEAR = 40        # 외국어가 나온 곳 앞뒤로 더 보는 조각 수
CHECK_WINDOW = 8       # 이어진 조각 이만큼 안에
CHECK_COUNT, CHECK_SUM = 3, 8.0  # 한 언어가 이만큼(조각 수, 합친 초)은 들려야 제안한다


@app.post("/langcheck")
def langcheck(path: str = Form(...), languages: str = Form("ko,ja,en")):
    """data/ 안 녹음(path)에 첫 언어가 아닌 말이 충분히 들리는지. langs가 비면 없음, at은 들린 곳 [시작, 끝, 언어] (앞에서부터 20곳)"""
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    f = _data_path(path)
    if not f.exists():
        raise HTTPException(404, "녹음 파일이 없어요")
    t0 = time.perf_counter()
    samples = load_audio(f.read_bytes(), f.suffix)
    cands = [c.strip() for c in languages.split(",") if c.strip()]
    units = [u for u in _lang_units(samples) if u[1] - u[0] >= CHECK_MIN_SEC]
    vad_sec = time.perf_counter() - t0
    seen: dict[int, str | None] = {}

    def look(i: int) -> str | None:
        if i not in seen:
            while time.time() - gpu.last_live < 10:  # 실시간 녹음이 시작됐으면 끝날 때까지 쉰다
                time.sleep(2)
            a, b = units[i]
            _, p = gpu.submit(_pick_language, samples[int(a * dz.SR):int(b * dz.SR)], cands, "", 0.0, 0.0).result()
            best = max(p, key=p.get)
            seen[i] = best if best != cands[0] and p[best] >= CHECK_PROB.get(best, 0.9) else None
        return seen[i]

    n = min(CHECK_UNITS, len(units))
    todo = [i for i in (int((k + 0.5) * len(units) / n) for k in range(n)) if look(i)]
    left = CHECK_NEAR
    while todo and left > 0:  # 외국어가 나온 곳에서 양옆으로 넓혀 본다
        i = todo.pop(0)
        for j in (i - 1, i + 1, i - 2, i + 2):
            if 0 <= j < len(units) and j not in seen and left > 0:
                left -= 1
                if look(j):
                    todo.append(j)
    hits = sorted((i, lg) for i, lg in seen.items() if lg)
    stat = {lg: (sum(1 for _, x in hits if x == lg), sum(units[i][1] - units[i][0] for i, x in hits if x == lg)) for lg in cands[1:]}

    def close(lg: str) -> bool:
        idx = [i for i, x in hits if x == lg]
        return any(len(w) >= CHECK_COUNT and sum(units[i][1] - units[i][0] for i in w) >= CHECK_SUM
                   for w in ([j for j in idx if i <= j < i + CHECK_WINDOW] for i in idx))
    sure = [lg for lg in stat if close(lg)]
    # 한 언어가 확실하면 다른 언어는 두 조각만 들려도 함께 알린다
    langs = [lg for lg, (c, sec) in stat.items() if sure and (lg in sure or c >= 2 and sec >= 5)]
    return {"langs": langs, "sec": round(sum(stat[lg][1] for lg in langs), 1),
            "at": [[round(units[i][0], 1), round(units[i][1], 1), lg] for i, lg in hits if lg in langs][:20],
            "units": len(units), "checked": len(seen), "hits": {lg: [c, round(sec, 1)] for lg, (c, sec) in stat.items()},
            "vad_sec": round(vad_sec, 1), "elapsed": round(time.perf_counter() - t0, 1)}


@app.post("/speech")
def speech(path: str = Form(...)):
    """data/ 안 녹음의 말소리 구간 [[시작, 끝], ...] (Silero VAD, GPU 안 씀). 결과에 말소리 구간이 없는 예전 녹음용"""
    f = _data_path(path)
    if not f.exists():
        raise HTTPException(404, "녹음 파일이 없어요")
    spans = hallucination.speech_spans(load_audio(f.read_bytes(), f.suffix))
    if spans is None:
        raise HTTPException(503, "VAD를 쓸 수 없어요")
    return {"speech": [[round(a, 2), round(b, 2)] for a, b in spans]}


@app.post("/embed")
def embed(audio: UploadFile = File(...), priority: str = Form("live"), cpu_only: bool = Form(False)):
    """발화 하나의 화자 임베딩(정규화된 192차원). 실시간 화자 라벨링용.
    cpu_only: GPU 차례에 넣지 않는다 (실시간 번역 녹음은 GPU를 번역 모델에 비워 둔다). 화자 모델이 CPU용이 아니면 409"""
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    if cpu_only and dz.MODEL != "campp":
        raise HTTPException(409, "화자 모델이 CPU용(campp)이 아니에요")
    samples = load_audio(audio.file.read(), Path(audio.filename or "").suffix)
    # 기본 모델(campp)은 CPU에서 돈다. GPU 차례에 세우면 Whisper와 gemma 뒤에서 10초 넘게 기다렸다
    vec = dz.embed_one(samples) if dz.MODEL == "campp" else gpu.submit(dz.embed_one, samples, priority=priority).result()
    return {"embedding": [round(float(x), 5) for x in vec]}


@app.post("/embed_windows")
def embed_windows(audio: UploadFile = File(...), win: float = Form(1.5), hop: float = Form(0.75)):
    """긴 발화를 짧은 창으로 훑은 화자 임베딩. 발화 안에서 목소리가 바뀌는 곳을 찾는다 (server/spk_split.py)"""
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    samples = load_audio(audio.file.read(), Path(audio.filename or "").suffix)
    wins = [(t, t + win) for t in np.arange(0.0, len(samples) / dz.SR - win + 0.01, max(hop, 0.1))]
    if not wins:
        return {"windows": [], "embeddings": []}
    embs = dz._embed(samples, wins) if dz.MODEL == "campp" else gpu.submit(dz._embed, samples, wins, priority="live").result()
    return {"windows": [[round(float(a), 3), round(float(b), 3)] for a, b in wins],
            "embeddings": [[round(float(x), 5) for x in e] for e in embs]}


class SpanRequest(BaseModel):
    path: str                  # data/ 안 녹음
    spans: list[list[float]]   # [[시작, 끝], ...] 낱말이나 구간
    join: bool = False         # 0.3초 안으로 이어진 것을 한 구간으로 묶는다 (낱말을 줄 때)
    win: float = 2.0
    hop: float = 1.0
    job: str = ""              # 멈출 때 쓸 이름


EMBED_PART = 32  # 이만큼씩 뽑을 때마다 진행을 알린다


def _embed_parts(job: str, samples: np.ndarray, wins: list) -> np.ndarray:
    """창을 몇 개씩 나눠 뽑으며 끝난 만큼을 PROGRESS에 적는다. 특징은 창마다 따로 뽑으므로 한 번에 뽑은 것과 같다"""
    parts = []
    for i in range(0, len(wins), EMBED_PART):
        cancel.check()
        _progress(job, i, len(wins), "voices")
        parts.append(dz._embed(samples, wins[i:i + EMBED_PART]))
    return np.concatenate(parts)


@app.post("/embed_spans")
def embed_spans(req: SpanRequest):
    """녹음의 고른 구간을 창으로 잘라 뽑은 목소리 특징. 등록한 목소리를 만들고 견줄 때 쓴다 (server/voices.py).
    embeddings는 float32를 이어 붙인 base64다 (긴 회의는 창이 수천 개라 글자로 보내면 크다)"""
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    f = _data_path(req.path)
    if not f.exists():
        raise HTTPException(404, "녹음 파일이 없어요")
    samples = load_audio(f.read_bytes(), f.suffix)
    total = len(samples) / dz.SR
    spans = [(max(0.0, a), min(total, b)) for a, b in req.spans if min(total, b) > max(0.0, a)]
    regions = dz._speech_regions([{"start": a, "end": b} for a, b in spans]) if req.join else spans
    wins = [w for w in dz._windows(regions, total, req.win, req.hop) if w[1] - w[0] >= 0.5]
    if not wins:
        return {"windows": [], "dim": 0, "embeddings": ""}
    try:
        if dz.MODEL == "campp":
            embs = cancel.run(req.job, _embed_parts, req.job, samples, wins)
        else:
            embs = gpu.submit(cancel.run, req.job, _embed_parts, req.job, samples, wins, priority="batch").result()
    except cancel.Cancelled:
        raise HTTPException(409, {"code": "stopped", "message": "멈췄어요"})
    finally:
        PROGRESS.pop(req.job, None)
    return {"windows": [[round(float(a), 3), round(float(b), 3)] for a, b in wins], "dim": int(embs.shape[1]),
            "embeddings": base64.b64encode(embs.astype("<f4").tobytes()).decode()}


# ---------- Apple 실시간 받아쓰기 (실시간 번역 녹음) ----------
# Neural Engine에서 돌아 GPU 큐를 거치지 않는다. 세션마다 언어별 도우미 프로세스를 띄운다 (worker/apple_live.py)
@app.get("/live/locales")
def live_locales():
    """도우미가 있는지, 지원·설치된 언어팩 (번역 탭이 엔진을 고르고 "언어팩 받기" 버튼을 보여 줄 때)"""
    info = apple_live.locale_info()
    info["map"] = apple_live.LOCALES
    return info


@app.post("/live/install")
def live_install(lang: str = Form(...)):
    """언어팩 내려받기. 사용자가 번역 탭에서 버튼을 눌렀을 때만 부른다"""
    if not apple_live.available():
        raise HTTPException(503, "Apple 받아쓰기 도우미가 없어요")
    out = apple_live.install(lang)
    if "error" in out:
        raise HTTPException(502, out["error"])
    return out


@app.post("/live/open")
def live_open(sid: str = Form(...), langs: str = Form("ko,en")):
    if not apple_live.available():
        raise HTTPException(503, "Apple 받아쓰기 도우미가 없어요")
    try:
        apple_live.open_session(sid, [x for x in langs.split(",") if x])
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/live/{sid}/audio")
async def live_audio(sid: str, request: Request, finalize: float = 0):
    """새 소리(16kHz 모노 s16le, 비어 있어도 됨)를 넣고 새로 확정된 구간과 임시 글자를 받는다.
    finalize=초: 서버가 말 끝을 알아챘다 → 그 시각(세션 시작부터 오디오 초)까지 바로 확정시킨다"""
    s = apple_live.SESSIONS.get(sid)
    if s is None:
        raise HTTPException(404, "받아쓰기 세션이 없어요")
    s.push(await request.body())
    if finalize > 0:
        s.finalize(finalize)
    return s.poll()


@app.delete("/live/{sid}")
def live_close(sid: str):
    s = apple_live.SESSIONS.pop(sid, None)
    if s is None:
        return {"segments": [], "partial": "", "error": None}
    return s.close()
