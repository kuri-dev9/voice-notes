"""실시간 화자 다시 묶기 기준값 조정: 정답 차례를 실시간처럼 짧은 발화(최대 4초)로 잘라 임베딩하고,
기준값·자투리 군집 규칙별로 화자 수와 정확도(시간 가중)를 본다.
사용법: python spk_tune.py <wav:정답json>...
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.optimize import linear_sum_assignment
from sklearn.cluster import AgglomerativeClustering

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker import diarize as dz  # noqa: E402

dz.load_encoder(str(Path(__file__).resolve().parents[2] / "data/worker/models/ecapa"))
import json  # noqa: E402

sets = []
for spec in sys.argv[1:]:
    wav, ref = spec.split(":")
    audio, _ = sf.read(wav, dtype="float32")
    turns = json.loads(Path(ref).read_text(encoding="utf-8"))
    utts = []
    for t in turns:
        s = t["start"]
        while t["end"] - s >= 0.8:
            e = min(t["end"], s + 4.0)
            if t["end"] - e < 0.8:
                e = t["end"]
            utts.append((s, e, t["speaker"]))
            s = e
    embs = np.stack([dz.embed_one(audio[int(s * 16000):int(e * 16000)]) for s, e, _ in utts])
    sets.append((Path(wav).stem, utts, embs, len({t["speaker"] for t in turns})))
    print(Path(wav).stem, len(utts), "발화", flush=True)


def cluster(embs, thr, min_n):
    labels = AgglomerativeClustering(n_clusters=None, distance_threshold=thr, metric="cosine",
                                     linkage="average").fit_predict(embs)
    ids, counts = np.unique(labels, return_counts=True)
    big = ids[counts >= min_n]
    if 0 < len(big) < len(ids):
        cent = np.stack([embs[labels == i].mean(0) for i in big])
        for i in np.where(~np.isin(labels, big))[0]:
            labels[i] = big[np.argmax(cent @ embs[i])]
    return labels


def acc(utts, labels):
    hyp = sorted(set(labels)); ref = sorted({u[2] for u in utts})
    m = np.zeros((len(hyp), len(ref)))
    for (s, e, r), h in zip(utts, labels):
        m[hyp.index(h), ref.index(r)] += e - s
    a, b = linear_sum_assignment(-m)
    return m[a, b].sum() / m.sum()


for min_n in (1, 2, 3):
    for thr in (0.45, 0.5, 0.55, 0.6, 0.62, 0.65):
        row = []
        for name, utts, embs, n in sets:
            lab = cluster(embs, thr, min_n)
            row.append(f"{name[:6]} {len(set(lab))}/{n}명 {acc(utts, lab):.0%}")
        print(f"min{min_n} thr{thr}: " + " | ".join(row))
