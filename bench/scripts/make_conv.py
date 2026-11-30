"""Zeroth Korean 문장을 이어 붙여 여러 명이 번갈아 말하는 가상 대화를 만든다.

화자별로 음량을 다르게 하고(마이크와의 거리 차이), 원하면 배경 소음을 섞는다.
결과: <이름>.wav, <이름>_noisy.wav, <이름>.json (차례별 화자/시작/끝/정답 문장)

사용법: python make_conv.py <test.parquet> <출력 디렉터리> <이름> <화자ID,콤마구분> <목표 초> <seed> [제외할 id 목록 json...]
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
src, out, name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
speakers = [int(s) for s in sys.argv[4].split(",")]
target, seed = float(sys.argv[5]), int(sys.argv[6])
# 다른 시험셋에 이미 쓴 문장은 빼서, 개발용(기준값 조정)과 평가용이 겹치지 않게 한다
exclude, exclude_text = set(), set()
for p in sys.argv[7:]:
    data = json.loads(Path(p).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        exclude |= set(data)
    else:
        exclude |= {t["id"] for t in data if "id" in t}
        exclude_text |= {t["text"] for t in data}
rng = random.Random(seed)
out.mkdir(parents=True, exist_ok=True)

rows = [r for r in pq.read_table(src).to_pylist() if r["speaker_id"] in speakers
        and r["id"] not in exclude and r["text"] not in exclude_text]
pool = {s: [r for r in rows if r["speaker_id"] == s] for s in speakers}
for p in pool.values():
    rng.shuffle(p)
gain = {s: 10 ** (rng.uniform(-6, 6) / 20) for s in speakers}

audio, turns, t, prev = [], [], 0.0, None
while t < target:
    cands = [s for s in speakers if pool[s] and s != prev]
    if not cands:
        break
    spk = rng.choice(cands)
    row = pool[spk].pop()
    clip, sr = sf.read(io.BytesIO(row["audio"]["bytes"]), dtype="float32")
    assert sr == SR
    clip = clip * gain[spk]
    turns.append({"id": row["id"], "speaker": spk, "start": round(t, 3),
                  "end": round(t + len(clip) / SR, 3), "text": row["text"]})
    audio.append(clip)
    t += len(clip) / SR
    gap = rng.uniform(0.1, 0.5)
    audio.append(np.zeros(int(gap * SR), dtype="float32"))
    t += gap
    prev = spk

clean = np.concatenate(audio)
clean = clean / max(1.0, np.abs(clean).max() / 0.95)
sf.write(out / f"{name}.wav", clean, SR)

# 배경 소음: 저주파가 강한 잡음(실내 웅웅거림 비슷)을 말소리 평균 대비 15dB 낮게
noise = np.cumsum(np.random.default_rng(seed).standard_normal(len(clean))).astype("float32")
noise -= np.convolve(noise, np.ones(400) / 400, mode="same")  # 너무 낮은 주파수 드리프트 제거
speech_rms = np.sqrt(np.mean(clean[np.abs(clean) > 0.01] ** 2))
noise *= speech_rms / np.sqrt(np.mean(noise ** 2)) / 10 ** (15 / 20)
noisy = clean + noise
sf.write(out / f"{name}_noisy.wav", noisy / max(1.0, np.abs(noisy).max() / 0.95), SR)

(out / f"{name}.json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")
counts = {s: sum(1 for x in turns if x["speaker"] == s) for s in speakers}
print(f"{name}: {t:.1f}초, {len(turns)}차례, 화자별 {counts}")
