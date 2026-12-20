"""화자 군집화 방식 비교 (전사는 고정, 임베딩은 한 번만 뽑아 재사용).

각 파일에 대해 원본과 '미세하게 바뀐' 버전(int16 저장 + 0.5dB 음량 변화)을 함께 돌려서
정확도뿐 아니라 작은 변화에 결과가 흔들리는지(안정성)도 본다.
사용법: python cluster_explore.py   (프로젝트 루트에서, 워커 venv로)
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.optimize import linear_sum_assignment
from sklearn.cluster import AgglomerativeClustering

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker import diarize as dz  # noqa: E402

R = Path("bench/results"); T = R / "testset"
CASES = [("conv", "conv", "conv"), ("dev5", "dev5", "dev5"),
         ("test6", "test6", "test6"), ("test6_noisy", "test6_noisy", "test6")]
dz.load_encoder("data/worker/models/ecapa")


def acc(lines, turns):
    hyp = sorted({l["speaker"] for l in lines}); ref = sorted({t["speaker"] for t in turns})
    m = np.zeros((len(hyp), len(ref)))
    for l in lines:
        for t in turns:
            ov = min(l["end"], t["end"]) - max(l["start"], t["start"])
            if ov > 0:
                m[hyp.index(l["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return m[r, c].sum() / m.sum()


def centroid_merge(embs, labels, sim_th):
    labels = labels.copy()
    while True:
        ids = np.unique(labels)
        if len(ids) < 2:
            return labels
        cent = dz._centroids(embs, labels, ids)
        sim = cent @ cent.T; np.fill_diagonal(sim, -1)
        a, b = np.unravel_index(np.argmax(sim), sim.shape)
        if sim[a, b] < sim_th:
            return labels
        labels[labels == ids[b]] = ids[a]


def small_merge(embs, labels):
    ids, counts = np.unique(labels, return_counts=True)
    big = ids[counts >= max(3, int(0.03 * len(embs)))]
    if 0 < len(big) < len(ids):
        cent = dz._centroids(embs, labels, big)
        for i in np.where(~np.isin(labels, big))[0]:
            labels[i] = big[np.argmax(cent @ embs[i])]
    return labels


def strategies(embs):
    out = {}
    agg = lambda th: AgglomerativeClustering(n_clusters=None, distance_threshold=th, metric="cosine",
                                             linkage="average").fit_predict(embs)
    out["A 현재(avg0.7+자투리)"] = small_merge(embs, agg(0.7))
    for over in ():
        base = small_merge(embs, agg(over))
        for s in (0.35, 0.45, 0.55):
            out[f"B 과분할{over}→중심병합{s}"] = centroid_merge(embs, base.copy(), s)
    return out


def grid_windows(regions, total):
    # 창 시작을 절대 시각 HOP 격자에 맞춘다: 단어 경계가 조금 바뀌어도 대부분의 창 위치가 그대로다
    wins = []
    for s, e in regions:
        if e - s < dz.MIN_WIN:
            c = (s + e) / 2
            wins.append((max(0.0, c - dz.MIN_WIN / 2), min(total, c + dz.MIN_WIN / 2)))
            continue
        k = int(np.floor(s / dz.HOP))
        while k * dz.HOP < e - dz.MIN_WIN / 2:
            ws, we = max(s, k * dz.HOP), min(e, k * dz.HOP + dz.WIN)
            if we - ws >= dz.MIN_WIN * 0.75:
                wins.append((ws, we))
            k += 1
    return wins


WINDOWINGS = {"구간기준": dz._windows, "격자": grid_windows}


def to_lines(words, wins, labels):
    centers = np.array([(s + e) / 2 for s, e in wins])
    lab = [int(labels[np.argmin(np.abs(centers - (w["start"] + w["end"]) / 2))]) for w in words]
    lab = dz._smooth(lab, words)
    lines = []
    for w, l in zip(words, lab):
        if lines and lines[-1]["speaker"] == l:
            lines[-1]["end"] = w["end"]
        else:
            lines.append({"speaker": l, "start": w["start"], "end": w["end"]})
    return lines


results: dict[str, list] = {}
for name, wavname, refname in CASES:
    turns = json.loads((T / f"{refname}.json").read_text(encoding="utf-8"))
    segs = json.loads((R / f"diar_{name}_n0.json").read_text(encoding="utf-8"))["result"]["segments"]
    words = [w for s in segs for w in s["words"] if w["word"].strip()]
    audio, _ = sf.read(str(T / f"{wavname}.wav"), dtype="float32")
    variants = {"원본": audio, "변형": np.round(np.clip(audio * 10 ** (-0.5 / 20), -1, 1) * 32767) / 32768}
    word_sets = {"": words}
    alt = R / f"alt_words_{name}.json"
    if alt.exists():  # 같은 오디오를 다시 전사했을 때의 단어 (타임스탬프가 조금씩 다름)
        word_sets["재전사"] = [w for s in json.loads(alt.read_text())["segments"] for w in s["words"] if w["word"].strip()]
    for wname, ws in word_sets.items():
      for winname, winfn in WINDOWINGS.items():
        wins = winfn(dz._speech_regions(ws), len(audio) / dz.SR)
        for vname, a in variants.items():
          if wname and vname != "원본":
              continue
          embs = dz._embed(a.astype(np.float32), wins)
          for sname, labels in strategies(embs).items():
            lines = to_lines(ws, wins, labels)
            results.setdefault(f"{winname} {sname}", []).append(
                (f"{name}/{wname or vname}", len({l['speaker'] for l in lines}), len({t['speaker'] for t in turns}), acc(lines, turns)))

for sname, rows in results.items():
    cells = "  ".join(f"{c}:{h}/{r} {a:.0%}" for c, h, r, a in rows)
    mean = np.mean([a for *_, a in rows]); exact = sum(h == r for _, h, r, _ in rows)
    print(f"{sname:<22} 평균 {mean:.1%}, 화자수 일치 {exact}/{len(rows)} | {cells}")
