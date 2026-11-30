"""Zeroth Korean 테스트셋으로 벤치마크용 음성을 만든다.

- utt/      : 문장 단위 wav 100개 + refs.json (정확도 측정용)
- conv.wav  : 화자 3명이 번갈아 말하는 가상 대화 (+ conv.json: 정답 문장/화자 구간)

사용법: python make_testset.py <test.parquet> <출력 디렉터리>
"""
import io
import json
import random
import sys
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import soundfile as sf

SR = 16000
random.seed(7)

src, out = Path(sys.argv[1]), Path(sys.argv[2])
rows = pq.read_table(src).to_pylist()
(out / "utt").mkdir(parents=True, exist_ok=True)


def load(row):
    data, sr = sf.read(io.BytesIO(row["audio"]["bytes"]), dtype="float32")
    assert sr == SR, sr
    return data


# 1) 문장 단위: 화자가 고르게 섞이도록 무작위 100개
sample = random.sample(rows, 100)
refs = {}
for row in sample:
    sf.write(out / "utt" / f"{row['id']}.wav", load(row), SR)
    refs[row["id"]] = row["text"]
(out / "utt" / "refs.json").write_text(json.dumps(refs, ensure_ascii=False, indent=1), encoding="utf-8")

# 2) 가상 대화: 화자 3명, 한 차례에 1~2문장, 차례 사이 0.3~0.9초 쉼, 약 3분
speakers = [118, 104, 121]
pool = {s: [r for r in rows if r["speaker_id"] == s and r["id"] not in refs] for s in speakers}
for p in pool.values():
    random.shuffle(p)

audio, turns, t = [], [], 0.0
while t < 180 and all(pool.values()):
    spk = random.choice([s for s in speakers if not turns or s != turns[-1]["speaker"]])
    for _ in range(random.choice([1, 1, 2])):
        if not pool[spk]:
            break
        row = pool[spk].pop()
        clip = load(row)
        turns.append({"speaker": spk, "start": round(t, 3), "end": round(t + len(clip) / SR, 3), "text": row["text"]})
        audio.append(clip)
        t += len(clip) / SR
        gap = random.uniform(0.15, 0.3)
        audio.append(np.zeros(int(gap * SR), dtype="float32"))
        t += gap
    gap = random.uniform(0.3, 0.9)
    audio.append(np.zeros(int(gap * SR), dtype="float32"))
    t += gap

sf.write(out / "conv.wav", np.concatenate(audio), SR)
(out / "conv.json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"utt: {len(refs)}개, conv: {t:.1f}초 / {len(turns)}문장")
