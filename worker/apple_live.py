"""Apple 실시간 받아쓰기 (macOS SpeechAnalyzer). 실시간 번역 녹음의 받아쓰기 엔진.

언어마다 도우미(apple_stt/stream.swift를 빌드한 data/worker/bin/apple_stt_stream)를 하나씩 띄워 같은 소리를 넣는다.
Apple 받아쓰기는 언어를 스스로 고르지 못해서, 한국어·영어를 동시에 돌리고 단어 조각의 신뢰도로 고른다
(bench/scripts/apple_eval.py와 같은 방식. 한·영 섞인 31차례 시험에서 줄 언어 100%, 영어 WER 76 → 15%).
- 계산은 Neural Engine에서 돌아 GPU를 쓰지 않는다 → Whisper rolling(GPU 거의 꽉 참) 대신 쓰면 번역(gemma4)이 GPU를 혼자 쓴다
- 확정: 도우미가 스스로 확정하거나, 서버가 말 끝을 알아채 finalize()를 보내면 그 시각까지 바로 확정한다
- 고르기: 모든 언어가 확정한 데까지(한쪽이 늦으면 WAIT_OTHER초만 기다림) 0.1초 칸마다 신뢰도가 높은 언어로 표를 매기고,
  앞뒤 1초 다수결로 다듬어 같은 언어가 이어지는 구간마다 그 언어의 조각을 쓴다
"""
import json
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

BIN = Path(os.environ.get("WORKER_APPLE_STT_BIN",
                          Path(__file__).resolve().parent.parent / "data" / "worker" / "bin" / "apple_stt_stream"))
# 번역 탭의 언어 코드 → Apple 언어팩 (같은 언어의 지역 버전은 하나를 받으면 같이 설치된다)
LOCALES = {"ko": "ko-KR", "en": "en-US", "ja": "ja-JP", "zh": "zh-CN", "es": "es-ES", "fr": "fr-FR", "de": "de-DE",
           "it": "it-IT", "pt": "pt-BR"}
CELL = 0.1         # 언어 표를 매기는 칸 (초)
SMOOTH = 10        # 앞뒤 이만큼 칸의 다수결로 다듬는다 (1초)
WAIT_OTHER = 1.0   # 한 언어가 확정한 뒤 다른 언어의 확정을 기다리는 최대 시간 (초, 벽시계)
# 이만큼 아무 요청이 없으면 세션을 닫는다. 서버는 녹음 중(연결이 끊겨 기다리는 동안도) 0.25초마다 소리를 넘기므로,
# 이만큼 조용하면 서버가 마무리를 못 하고 죽었거나 시험 도구가 세션을 버린 것이다
IDLE_CLOSE = 60
# 진단용: 1이면 세션마다 도우미 출력을 data/worker/apple_live/<sid>.json에 남긴다 (apple_eval.py 원본과 같은 모양이라
# bench/scripts/apple_live_replay.py로 다시 돌려 볼 수 있다)
DUMP = os.environ.get("WORKER_APPLE_DUMP", "0") == "1"
DUMP_DIR = BIN.parent.parent / "apple_live"


def available() -> bool:
    return BIN.exists() and os.access(BIN, os.X_OK)


def locale_info() -> dict:
    """{"available", "supported": [...], "installed": [...]} (도우미가 없으면 available False)"""
    if not available():
        return {"available": False, "supported": [], "installed": [], "reason": "도우미가 빌드되지 않았어요" if sys.platform == "darwin" else "Apple 받아쓰기는 맥에서만 돼요"}
    try:
        out = subprocess.run([str(BIN), "--locales"], capture_output=True, text=True, timeout=20).stdout
        return json.loads(out.strip().splitlines()[-1])
    except Exception as e:
        return {"available": False, "supported": [], "installed": [], "reason": str(e)}


def install(lang: str) -> dict:
    """언어팩 내려받기 (사용자가 버튼을 눌렀을 때만). 몇십 초~몇 분 걸릴 수 있다"""
    loc = LOCALES.get(lang, lang)
    out = subprocess.run([str(BIN), "--install", loc], capture_output=True, text=True, timeout=900).stdout
    return json.loads(out.strip().splitlines()[-1])


def has_text(s: str) -> bool:
    return any(c.isalnum() for c in s)


# 로마자가 아닌 글자를 쓰는 언어. 이 언어의 엔진이 낸 임시 글이 거의 로마자면 다른 언어(영어 등) 말을 억지로 받아쓴 것이다
# ("20% is plin los What do youthin…")
_NATIVE = {"ko": lambda c: "\uac00" <= c <= "\ud7a3" or "\u3131" <= c <= "\u318e",
           "ja": lambda c: "\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff",
           "zh": lambda c: "\u4e00" <= c <= "\u9fff"}


def foreign_script(lang: str, text: str) -> bool:
    """lang 엔진의 글이 그 언어 글자가 아닌 것(로마자)으로 대부분 채워졌는가"""
    native = _NATIVE.get(lang)
    letters = [c for c in text if c.isalpha()]
    if native is None or len(letters) < 3:
        return False
    return sum(map(native, letters)) < 0.3 * len(letters)


def sound_len(text: str) -> float:
    """대략 소리 길이: 한글·한자·가나 한 글자는 로마자 2.5자로 친다"""
    return sum(2.5 if any(f(c) for f in _NATIVE.values()) else 1.0 for c in text if c.isalpha() or c.isdigit())


class _Engine:
    """도우미 프로세스 하나 (언어 하나)"""

    def __init__(self, lang: str, t0: float):
        self.lang = lang
        self.t0 = t0
        self.raw: list[dict] | None = [] if DUMP else None
        self.proc = subprocess.Popen([str(BIN), LOCALES.get(lang, lang)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.lock = threading.Lock()
        self.words: list[tuple] = []   # 확정 조각 (글, 시작, 끝, 신뢰도, 도착 벽시계)
        self.through = 0.0             # 이 언어가 확정을 마친 오디오 시각
        self.volatile = ""
        self.vol_end = 0.0             # 임시 결과가 덮는 끝 (이 언어가 아직 확정하지 않고 붙들고 있는 소리)
        self.error: str | None = None
        self.ready = threading.Event()
        self.done = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            try:
                r = json.loads(raw)
            except ValueError:
                continue
            now = time.monotonic()
            if self.raw is not None:
                self.raw.append({**r, "t": round(now - self.t0, 3)})
            with self.lock:
                if "error" in r:
                    self.error = r["error"]
                    self.ready.set()
                elif r.get("ready"):
                    self.ready.set()
                elif "finalized" in r:
                    self.through = max(self.through, r["finalized"])
                elif r.get("done"):
                    self.through = float("inf")
                elif r.get("final"):
                    self.words += [(w[0], w[1], w[2], w[3], now) for w in r.get("words", []) if has_text(w[0])]
                    self.through = max(self.through, r["end"])
                    self.volatile = ""
                elif "text" in r:
                    self.volatile = r["text"]
                    self.vol_end = r.get("end", 0.0) if r["text"].strip() else 0.0
        with self.lock:
            if self.through != float("inf") and self.error is None:
                self.error = f"도우미가 끝났어요 (code {self.proc.poll()})"
        self.ready.set()
        self.done.set()

    def send(self, kind: bytes, body: bytes = b"") -> None:
        try:
            self.proc.stdin.write(kind + struct.pack("<I", len(body)) + body)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            with self.lock:
                self.error = self.error or f"도우미에 보낼 수 없어요: {e}"

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass


class LiveSession:
    def __init__(self, langs: list[str], sid: str = ""):
        self.langs = langs
        self.sid = sid
        self.t0 = time.monotonic()
        self.engines = {lg: _Engine(lg, self.t0) for lg in langs}
        self.lock = threading.Lock()
        self.committed = 0.0           # 여기(오디오 초)까지 고르기를 마쳤다
        self.lead: list[tuple] = []    # (벽시계, 그때 가장 앞선 언어의 확정 시각) 기록: 늦은 언어를 기다리는 한도
        self.cur = langs[0]            # 마지막으로 확정한 구간의 언어 (임시 글자를 어느 쪽 것으로 보여 줄지)
        # 늦게 오는 확정 조각을 위해 고르기를 마친 지점을 마지막으로 고른 단어 끝까지만 옮긴다 (일본어가 든 쌍만).
        # 한·일 시험에서 한국어 엔진이 일본어 말 구간을 곧바로 "말 없음"으로 확정하고 일본어 엔진은 1초 넘게 늦게 확정해서,
        # 그 구간이 이미 지나간 것으로 처리돼 일본어 한 차례가 통째로(78.8~84.5초), 또는 앞부분이 사라졌다.
        # 한·영은 시험으로 맞춰 둔 지금 동작을 그대로 둔다
        self.hold_late = "ja" in langs
        self.touched = time.monotonic()
        self.fed = 0                   # 넣은 샘플 수

    def push(self, pcm: bytes) -> None:
        self.touched = time.monotonic()
        if pcm:
            self.fed += len(pcm) // 2
            for e in self.engines.values():
                e.send(b"A", pcm)

    def finalize(self, through: float = 0.0) -> None:
        """through(오디오 초)까지 바로 확정시킨다 (0이면 넣은 데까지)"""
        self.touched = time.monotonic()
        for e in self.engines.values():
            e.send(b"F", struct.pack("<d", through) if through > 0 else b"")

    def error(self) -> str | None:
        for e in self.engines.values():
            with e.lock:
                if e.error:
                    return f"{e.lang}: {e.error}"
        return None

    def poll(self, final: bool = False) -> dict:
        """새로 확정된 구간들과 지금 임시 글자"""
        self.touched = time.monotonic()
        with self.lock:
            now = time.monotonic()
            snap = {}
            for lg, e in self.engines.items():
                with e.lock:
                    snap[lg] = (list(e.words), e.through, e.volatile, e.vol_end)
            lead = max(s[1] for s in snap.values())
            if not self.lead or lead > self.lead[-1][1]:
                self.lead.append((now, lead))
            # 모든 언어가 확정한 데까지. 늦은 쪽이 그 뒤 소리를 임시 결과로 붙들고 있지 않은데(그 소리에 할 말이 없음)
            # WAIT_OTHER초 넘게 늦으면 앞선 쪽 기준으로 간다. 붙들고 있으면 확정할 때까지 기다린다 (안 기다리면 그 언어의
            # 긴 문장 가운데 단어가 늦게 확정돼 버려졌다: "아마 대기 전력" → "아마 전력")
            waited = max((x for t, x in self.lead if now - t >= WAIT_OTHER), default=0.0)
            bounds = [s[1] if s[2] and s[3] > s[1] else max(s[1], waited) for s in snap.values()]
            horizon = float("inf") if final else min(bounds)
            self.lead = [x for x in self.lead if now - x[0] < WAIT_OTHER] or self.lead[-1:]
            segs = self._choose(snap, horizon) if horizon > self.committed else []
            if segs:
                self.cur = segs[-1]["lang"]
            plang, sure = self._partial_lang(snap)
            words, _, vol, _ = snap[plang]
            pend = [w for w in words if (w[1] + w[2]) / 2 >= self.committed]
            ptext = "".join(w[0] for w in pend).strip()
            partial = (ptext + (" " if ptext and vol else "") + vol).strip()
            n = sum(len(w[0]) for w in pend)
            # 임시 결과에는 신뢰도가 없다: 아직 고르지 않은 확정 조각이 있을 때만 그 신뢰도를 준다
            pconf = round(sum(max(w[3], 0) * len(w[0]) for w in pend) / n, 3) if n else None
            return {"segments": segs, "partial": partial, "partial_lang": plang, "partial_conf": pconf,
                    "partial_sure": sure,
                    "lang": self.cur, "error": self.error(), "audio_sec": round(self.fed / 16000, 2)}

    def _partial_lang(self, snap: dict) -> tuple[str, bool]:
        """임시 글자를 보여 줄 언어. 전에는 마지막으로 확정한 언어를 그대로 써서, 영어 다음에 한국어로 말하면 영어 엔진이
        첫소리만 듣고 멈춘 "She kill you"가 한국어 엔진의 "실험실 결과는 어제…" 대신 몇 초 동안 떠 있었다.
        그 말의 언어 엔진은 임시 결과를 계속 늘려 가고(덮는 끝이 뒤로 감), 다른 언어 엔진은 멈추거나 로마자로 받아쓰거나
        훨씬 짧게 받아쓴다. 말 첫머리에는 두 엔진이 같은 소리를 저마다 비슷한 길이로 받아써서("안녕하세요" / "And young
        asel") 가릴 수 없다 → (언어, 확실한가). 확실하지 않으면 서버가 초벌 번역을 하지 않는다"""
        live = {lg: s[3] for lg, s in snap.items() if s[2].strip()}
        if not live:
            return self.cur, True
        far = max(live.values())
        cands = [lg for lg, end in live.items() if end >= far - 0.3]
        if len(cands) > 1:
            cands = [lg for lg in cands if not foreign_script(lg, snap[lg][2])] or cands
        if len(cands) > 1:
            size = sorted(((sound_len(snap[lg][2]), lg) for lg in cands), reverse=True)
            if size[0][0] >= 2 * size[1][0]:
                return size[0][1], True
            return (self.cur if self.cur in cands else cands[0]), False
        return cands[0], True

    def _choose(self, snap: dict, horizon: float) -> list[dict]:
        lo = self.committed
        ws = {lg: [w for w in s[0] if lo <= (w[1] + w[2]) / 2 < horizon] for lg, s in snap.items()}
        allw = [w for v in ws.values() for w in v]
        if not allw:
            if horizon != float("inf") and not self.hold_late:
                self.committed = max(self.committed, horizon)
            return []
        hi = max(w[2] for w in allw) if horizon == float("inf") else horizon
        if self.hold_late and horizon != float("inf"):
            # 고른 데까지만 (그 뒤 소리는 늦은 언어의 조각이 와도 받는다)
            self.committed = max(self.committed, max(w[2] for w in allw))
        else:
            self.committed = max(self.committed, hi)
        if len(self.langs) == 1:
            lg = self.langs[0]
            return self._segments([(lg, ws[lg])])
        n = int((hi - lo) / CELL) + 2
        conf = {lg: [None] * n for lg in ws}
        for lg, v in ws.items():
            for w in v:
                for k in range(max(0, int((w[1] - lo) / CELL)), min(n, int((w[2] - lo) / CELL) + 1)):
                    conf[lg][k] = max(w[3], 0.0)
        raw = []
        for k in range(n):
            cs = [(conf[lg][k], lg) for lg in ws if conf[lg][k] is not None]
            raw.append(max(cs)[1] if cs else None)
        lab = []
        for k in range(n):
            near = [x for x in raw[max(0, k - SMOOTH):k + SMOOTH + 1] if x]
            lab.append(max(set(near), key=near.count) if raw[k] and near else None)
        # 같은 언어가 이어지는 칸 → 그 언어 조각 (조각은 가운데 시각이 든 칸으로)
        runs = []
        for k, lg in enumerate(lab):
            if lg is None:
                continue
            if runs and runs[-1][0] == lg:
                runs[-1][2] = k
            else:
                runs.append([lg, k, k])
        parts = []
        for i, (lg, a, b) in enumerate(runs):
            s = lo + a * CELL if i else lo - 1
            e = lo + (runs[i + 1][1]) * CELL if i + 1 < len(runs) else hi + 1
            parts.append((lg, [w for w in ws[lg] if s <= (w[1] + w[2]) / 2 < e]))
        return self._segments(parts)

    @staticmethod
    def _segments(parts: list[tuple]) -> list[dict]:
        out = []
        for lg, v in parts:
            v = sorted(v, key=lambda w: w[1])
            if not v:
                continue
            n = sum(len(w[0]) for w in v)
            conf = sum(max(w[3], 0) * len(w[0]) for w in v) / n if n else 0.0
            if out and out[-1]["lang"] == lg:
                out[-1]["words"] += [{"word": w[0], "start": round(w[1], 3), "end": round(w[2], 3),
                                      "conf": round(max(w[3], 0), 3)} for w in v]
                out[-1]["end"] = round(v[-1][2], 3)
                continue
            out.append({"lang": lg, "start": round(v[0][1], 3), "end": round(v[-1][2], 3), "conf": round(conf, 3),
                        "words": [{"word": w[0], "start": round(w[1], 3), "end": round(w[2], 3),
                                   "conf": round(max(w[3], 0), 3)} for w in v]})
        for s in out:
            s["text"] = "".join(w["word"] for w in s["words"]).strip()
        return out

    def close(self, wait: float = 10.0) -> dict:
        """남은 소리를 모두 확정하고 마지막 구간들을 돌려준다"""
        for e in self.engines.values():
            e.close()
        deadline = time.monotonic() + wait
        for e in self.engines.values():
            e.done.wait(max(0.0, deadline - time.monotonic()))
        out = self.poll(final=True)
        for e in self.engines.values():
            if e.proc.poll() is None:
                e.proc.kill()
        if DUMP and self.sid:
            DUMP_DIR.mkdir(parents=True, exist_ok=True)
            (DUMP_DIR / f"{self.sid}.json").write_text(json.dumps({"wav": "", "results": [
                {"raw": {LOCALES.get(lg, lg): e.raw for lg, e in self.engines.items()}}]}, ensure_ascii=False))
        return out


SESSIONS: dict[str, LiveSession] = {}
_LOCK = threading.Lock()


def reap_idle() -> int:
    """오래 안 쓴 세션을 닫는다 (워커가 30초마다 부른다). 닫은 수"""
    with _LOCK:
        idle = [SESSIONS.pop(k) for k, s in list(SESSIONS.items()) if time.monotonic() - s.touched > IDLE_CLOSE]
    for s in idle:
        s.close(wait=0)
    return len(idle)


def close_all() -> None:
    """워커가 꺼질 때: 모든 도우미를 닫는다"""
    with _LOCK:
        alls = list(SESSIONS.values())
        SESSIONS.clear()
    for s in alls:
        s.close(wait=0)


def kill_strays() -> int:
    """워커가 켜질 때: 예전 워커가 남긴 도우미를 끈다 (이 워커가 띄운 것은 아직 없다). 끈 수"""
    if sys.platform != "darwin":
        return 0
    r = subprocess.run(["pkill", "-f", str(BIN)], capture_output=True)
    return 0 if r.returncode else 1


def open_session(sid: str, langs: list[str]) -> LiveSession:
    reap_idle()
    with _LOCK:
        old = SESSIONS.pop(sid, None)
    if old:
        old.close(wait=0)
    s = LiveSession(langs, sid)
    # 언어팩이 없거나 도우미가 바로 죽으면 여기서 알린다 (도우미는 준비되면 {"ready": true}를 찍는다)
    for e in s.engines.values():
        e.ready.wait(10)
    err = s.error() or next((f"{e.lang}: 도우미가 준비되지 않았어요" for e in s.engines.values() if not e.ready.is_set()), None)
    if err:
        s.close(wait=0)
        raise RuntimeError(err)
    with _LOCK:
        SESSIONS[sid] = s
    return s
