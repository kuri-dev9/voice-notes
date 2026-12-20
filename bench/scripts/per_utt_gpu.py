"""실시간 받아쓰기를 "발화가 끝날 때 그 발화만 한 번" 하는 방식으로 바꾸면 GPU를 얼마나 쓰는지 잰다 (시험용).

1) 워커로 전체를 한 번 받아써서 단어 시각을 얻고, GAP초 이상 쉬는 곳에서 발화로 나눈다.
2) 발화마다 /transcribe(priority=live, 용어집 힌트 포함)를 한 번씩 불러 걸린 시간을 더한다.
3) 발화 결과를 이어 붙여 CER을 잰다.

사용법: python per_utt_gpu.py <wav> <정답 json> [GAP=0.5]
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import io
import json
import re
import sys
from pathlib import Path

import jiwer
import numpy as np
import requests
import soundfile as sf

WORKER = "http://127.0.0.1:8096"
WEB = "http://127.0.0.1:8095"
wav, ref = Path(sys.argv[1]), Path(sys.argv[2])
GAP = float(sys.argv[3]) if len(sys.argv) > 3 else 0.5
turns = json.loads(ref.read_text(encoding="utf-8"))
audio, sr = sf.read(str(wav), dtype="float32")
prompt = requests.get(f"{WEB}/api/glossary").json()["prompt"]


def norm(s):
    return re.sub(r"[^\w]|_", "", s.lower())


def transcribe(samples, **fields):
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
    return requests.post(f"{WORKER}/transcribe", files={"audio": ("u.wav", buf.getvalue())},
                         data={"language": "ko", **{k: str(v).lower() if isinstance(v, bool) else str(v)
                                                     for k, v in fields.items()}}).json()


full = transcribe(audio, word_timestamps=True, initial_prompt=prompt)
words = [w for s in full["segments"] for w in s["words"] if w["word"].strip()]
utts = []
for w in words:
    if utts and w["start"] - utts[-1][1] < GAP:
        utts[-1][1] = w["end"]
    else:
        utts.append([w["start"], w["end"]])

texts, elapsed = [], []
for s, e in utts:
    # 실시간에서는 발화 끝을 0.2초쯤 더 받은 뒤 넘긴다고 보고 앞뒤를 조금 넓힌다
    a, b = max(0, int((s - 0.2) * sr)), min(len(audio), int((e + 0.2) * sr))
    r = transcribe(audio[a:b], priority="live", initial_prompt=prompt)
    texts.append(r["text"])
    elapsed.append(r["elapsed"])

ref_text = norm(" ".join(t["text"] for t in turns))
el = np.array(elapsed)
print(json.dumps({
    "file": wav.name, "audio_sec": round(len(audio) / sr, 1), "gap": GAP, "발화수": len(utts),
    "발화길이_평균": round(float(np.mean([e - s for s, e in utts])), 2),
    "GPU_합계_sec": round(float(el.sum()), 1), "발화당_평균_sec": round(float(el.mean()), 3),
    "발화당_p90_sec": round(float(np.percentile(el, 90)), 3),
    "CER_발화별": round(jiwer.cer(ref_text, norm(" ".join(texts))), 4),
    "CER_한번에": round(jiwer.cer(ref_text, norm(full["text"])), 4),
    "한번에_GPU_sec": full["elapsed"],
}, ensure_ascii=False))
