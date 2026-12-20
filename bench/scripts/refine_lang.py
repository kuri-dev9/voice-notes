"""혼합 방식 시험: Apple이 확정한 발화 구간만 Whisper turbo로 한 번 다시 받아쓸 때, 언어를 Apple 것으로 줄지(hint)
Whisper가 고르게 할지(auto, 후보 ko·en, Apple 언어를 직전 언어로)를 비교한다.
입력: stream_sim 결과 json(translate.utterances: start, end, lang, text)과 wav, 정답 json. 워커 /transcribe를 부른다.
사용법: worker/.venv/bin/python refine_lang.py <stream_sim 결과.json> <wav> <정답.json>
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import io
import json
import sys
import time
import wave

import numpy as np
import requests
import soundfile as sf

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from stt_metrics import evaluate  # noqa: E402

WORKER = "http://127.0.0.1:8096"
PAD = 0.3
SWITCH = sys.argv[4] if len(sys.argv) > 4 else "0.8"  # auto: Apple 언어에서 바꾸려면 필요한 확률
res, wav, ref = sys.argv[1:4]
utts = json.load(open(res, encoding="utf-8"))["translate"]["utterances"]
turns = json.load(open(ref, encoding="utf-8"))
audio, sr = sf.read(wav, dtype="float32")


def wav_bytes(x):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return b.getvalue()


out = {"apple": [], "hint": [], "auto": []}
secs = {"hint": [], "auto": []}
agree = 0
for u in utts:
    out["apple"].append(u["text"])
    if u["end"] - u["start"] < 1.0:
        out["hint"].append(u["text"]); out["auto"].append(u["text"]); continue
    seg = audio[int(max(0, u["start"] - PAD) * sr):int((u["end"] + PAD) * sr)]
    langs = {}
    for mode, fields in (("hint", {"language": u["lang"]}),
                         ("auto", {"language": "auto", "languages": "ko,en", "lang_prev": u["lang"], "lang_switch": SWITCH})):
        t0 = time.perf_counter()
        r = requests.post(f"{WORKER}/transcribe", files={"audio": ("u.wav", wav_bytes(seg), "audio/wav")},
                          data={**fields, "priority": "live"}).json()
        secs[mode].append(time.perf_counter() - t0)
        text = " ".join(s["text"].strip() for s in r["segments"]).strip()
        out[mode].append(text or u["text"])
        langs[mode] = r.get("language")
    agree += langs["hint"] == langs["auto"] if "auto" in langs else 0
for k, v in out.items():
    final = " ".join(v)
    m = evaluate([(0, final, final)], turns, final_text=final)
    print(k, {x: m.get(x) for x in ("cer_전체", "ko_cer", "en_wer", "언어_맞음")})
med = lambda xs: round(float(np.median(xs)), 2)
print("whisper 한 번 걸린 시간 중앙", {k: med(v) for k, v in secs.items()}, "언어 같음", agree, "/", len(secs["auto"]))
