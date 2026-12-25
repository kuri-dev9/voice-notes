"""무음·잡음 구간에서 Whisper가 지어낸 조각을 거른다 (정밀 처리와 실시간 받아쓰기 모두 /transcribe를 거치므로 여기서 한 번).

Whisper는 조용한 구간에서 유튜브 자막으로 배운 문장("다음 영상에서 만나요", "감사합니다")을 지어낸다.
mlx_whisper는 no_speech_prob를 0으로만 돌려줘서 Whisper 자체 무음 판정을 쓸 수 없다.
그래서 Silero VAD(sherpa-onnx, CPU)로 조각 구간에 말소리가 있는지 보고, 다음 경우만 버린다.
  1. 유튜브 끝인사 문장만 있는 조각: 회의에서 실제로 말할 일이 거의 없어서 말소리가 있어도 버린다.
  2. 말소리가 거의 없는(VAD 비율 < 0.1) 조각 중에서 흔한 인사말만 있거나 확신도(avg_logprob)가 낮은 것.
VAD만으로 버리면 잡음 섞인 진짜 말도 버려서(잡음 시험 세트에서 CER 2~9%p 나빠짐) 문장·확신도 조건을 함께 건다.
진짜로 말한 "감사합니다"는 VAD가 말소리로 잡으므로 남는다.
시험: bench/scripts/hallucination_check.py
"""
import os
import re
import threading
import urllib.request
from pathlib import Path

import numpy as np

from worker import cancel
from worker.paths import native

SR = 16000
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
VAD_PATH = Path(__file__).resolve().parent.parent / "data" / "worker" / "models" / "silero" / "silero_vad.onnx"
ENABLED = os.environ.get("WORKER_HALLUCINATION_FILTER", "1") != "0"
SPEECH_MIN = 0.1      # 조각 구간(앞뒤 0.2초 포함) 중 말소리 비율이 이보다 낮으면 "말소리 없음"
NOISE_TARGET = float(os.environ.get("WORKER_VAD_NOISE", "0.02"))
LOW_LOGPROB = -1.0    # 말소리 없는 구간에서 이보다 확신이 낮으면 지어낸 것으로 본다
# 말소리가 있어도 버리는 유튜브 끝인사
OUTRO = ["다음 영상에서 만나요", "시청해 주셔서 감사합니다", "시청해주셔서 감사합니다", "구독과 좋아요",
         "구독 좋아요", "좋아요와 구독", "알림 설정"]
# 자막 제작자 문구 ("한글자막 by 한효정" 등). 이름이 매번 달라서 패턴으로 본다
CREDIT = re.compile(r"(한글\s*)?자막\s*(by|제공|제작)|^\s*by\s+\S+\s*$", re.I)
# 말소리가 없을 때만 버리는 흔한 인사말과 군소리 (진짜로 말할 수도 있다). "네"는 잡음 속 진짜 맞장구까지 버려서 뺐다
COMMON = ["감사합니다", "고맙습니다", "죄송합니다", "안녕하세요", "수고하셨습니다", "아", "어", "음", "응"]
_norm = lambda s: re.sub(r"[^\w]|_", "", s.lower())
_OUTRO = sorted({_norm(p) for p in OUTRO}, key=len, reverse=True)
_COMMON = sorted({_norm(p) for p in COMMON}, key=len, reverse=True)

# 여러 언어로 받아쓴 조각(lang이 있음)에서만: 일본어·영어 자막 끝인사
_OUTRO_FOREIGN = {"ja": [_norm(p) for p in ("ご視聴ありがとうございました", "チャンネル登録", "高評価")],
                  "en": [_norm(p) for p in ("Thanks for watching", "Thank you for watching", "Please subscribe")]}

_lock = threading.Lock()
_vad_ok: bool | None = None


def _only(text: str, phrases: list[str]) -> bool:
    """조각 글자가 이 문장들(반복 포함)로만 이루어졌으면 True. 남는 글자가 2자 이하면 같은 것으로 본다."""
    t = _norm(text)
    if not t:
        return False
    rest = t
    for p in phrases:
        rest = rest.replace(p, "")
    return len(rest) <= 2 and len(rest) < len(t)


def _vad_model() -> bool:
    global _vad_ok
    with _lock:
        if _vad_ok is None:
            try:
                if not VAD_PATH.exists():
                    VAD_PATH.parent.mkdir(parents=True, exist_ok=True)
                    urllib.request.urlretrieve(VAD_URL, VAD_PATH)
                import sherpa_onnx  # noqa: F401
                _vad_ok = True
            except Exception as e:  # 모델이 없으면 끝인사 규칙만 쓴다
                print(f"[hallucination] Silero VAD를 쓸 수 없음: {e}")
                _vad_ok = False
        return _vad_ok


def speech_spans(audio: np.ndarray, gain: float = 0.0, threshold: float = 0.5) -> list[tuple[float, float]] | None:
    """말소리 구간(초). 멀리서 들린 작은 소리는 Silero가 놓쳐서 소리 크기를 먼저 맞춘다.
    gain을 주면(실시간: 녹음 전체에서 잰 값) 그대로 쓰고, 0이면 이 오디오에서 잰다."""
    if not _vad_model():
        return None
    import sherpa_onnx
    n = len(audio) // 1600
    if n == 0:
        return []
    frames = np.sqrt(np.mean(audio[: n * 1600].reshape(n, 1600) ** 2, axis=1))
    # 큰 소리는 0.1 정도로 맞추되, 잡음 바닥(하위 10%)은 NOISE_TARGET을 넘지 않게 한다.
    # 무음뿐인 실시간 조각을 크게 키우면 Silero가 잡음을 말소리로 본다
    gain = gain or min(0.1 / max(float(np.percentile(frames, 95)), 1e-5),
               NOISE_TARGET / max(float(np.percentile(frames, 10)), 1e-5), 100.0)
    a = (audio * gain).astype(np.float32)
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = native(VAD_PATH)
    cfg.silero_vad.threshold = threshold
    cfg.silero_vad.min_silence_duration = 0.25
    cfg.silero_vad.min_speech_duration = 0.1
    cfg.sample_rate = SR
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=len(a) / SR + 5)
    spans = []

    def drain():
        while not vad.empty():
            spans.append((vad.front.start / SR, (vad.front.start + len(vad.front.samples)) / SR))
            vad.pop()

    for i in range(0, len(a), 512):
        if i % 16384 == 0:
            cancel.check()
        vad.accept_waveform(a[i:i + 512])
        drain()
    vad.flush()
    drain()
    return spans


def speech_ratio(spans: list[tuple[float, float]], start: float, end: float) -> float:
    s, e = start - 0.2, end + 0.2
    return sum(max(0.0, min(e, b) - max(s, a)) for a, b in spans) / (e - s)


def judge(seg: dict, spans) -> str | None:
    """버릴 이유를 돌려준다 (남기면 None)."""
    if _only(seg["text"], _OUTRO):
        return "outro"
    if seg.get("lang") in _OUTRO_FOREIGN and _only(seg["text"], _OUTRO_FOREIGN[seg["lang"]]):
        return "outro"
    if CREDIT.search(seg["text"]) and len(_norm(seg["text"])) <= 20:
        return "credit"
    if spans is None or speech_ratio(spans, seg["start"], seg["end"]) >= SPEECH_MIN:
        return None
    if _only(seg["text"], _COMMON):
        return "common_no_speech"
    if seg.get("avg_logprob", 0) < LOW_LOGPROB:
        return "low_logprob_no_speech"
    return None


def filter_segments(audio: np.ndarray, segments: list[dict], gain: float = 0.0,
                    speech: list | None = None) -> tuple[list[dict], list[dict]]:
    """(남긴 조각, 버린 기록). segments의 start/end는 audio 기준 초."""
    if not ENABLED or not segments:
        return segments, []
    spans = speech_spans(audio, gain)
    if speech is not None and spans:
        speech.extend(spans)  # 부른 쪽이 같은 값을 다시 재지 않게
    keep, dropped = [], []
    for s in segments:
        why = judge(s, spans)
        if why:
            dropped.append({"start": s["start"], "end": s["end"], "text": s["text"], "reason": why})
        else:
            keep.append(s)
    return keep, dropped
