"""화자 분리 지표 (diar_compare.py, live_spk_sim.py 공용)"""
import numpy as np
from scipy.optimize import linear_sum_assignment


def speaker_accuracy(lines, turns):
    hyp = sorted({ln["speaker"] for ln in lines})
    ref = sorted({t["speaker"] for t in turns})
    if not hyp:
        return 0.0
    m = np.zeros((len(hyp), len(ref)))
    for ln in lines:
        for t in turns:
            ov = min(ln["end"], t["end"]) - max(ln["start"], t["start"])
            if ov > 0:
                m[hyp.index(ln["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return float(m[r, c].sum() / max(m.sum(), 1e-9))


def der(lines, turns, total):
    n = int(total * 100) + 1
    ref_ids = {s: i for i, s in enumerate(sorted({t["speaker"] for t in turns}))}
    hyp_ids = {s: i for i, s in enumerate(sorted({ln["speaker"] for ln in lines}))}
    ref = np.full(n, -1)
    for t in turns:
        ref[int(t["start"] * 100):int(t["end"] * 100)] = ref_ids[t["speaker"]]
    hyp = np.full(n, -1)
    for ln in lines:
        hyp[int(ln["start"] * 100):int(ln["end"] * 100)] = hyp_ids[ln["speaker"]]
    both = (ref >= 0) & (hyp >= 0)
    m = np.zeros((max(len(hyp_ids), 1), len(ref_ids)))
    np.add.at(m, (hyp[both], ref[both]), 1)
    r, c = linear_sum_assignment(-m)
    correct = m[r, c].sum()
    miss = ((ref >= 0) & (hyp < 0)).sum()
    fa = ((ref < 0) & (hyp >= 0)).sum()
    conf = both.sum() - correct
    return float((miss + fa + conf) / max((ref >= 0).sum(), 1))


def speaker_hit(lines, turns):
    """정답 말 시간 중 올바른 화자로 표시된 비율 (못 받아쓴 말도 분모에 들어간다). speaker_accuracy는 받아쓴 말만 본다"""
    hyp = sorted({ln["speaker"] for ln in lines})
    ref = sorted({t["speaker"] for t in turns})
    total = sum(t["end"] - t["start"] for t in turns)
    if not hyp or not total:
        return 0.0
    m = np.zeros((len(hyp), len(ref)))
    for ln in lines:
        for t in turns:
            ov = min(ln["end"], t["end"]) - max(ln["start"], t["start"])
            if ov > 0:
                m[hyp.index(ln["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return float(m[r, c].sum() / total)
