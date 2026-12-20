"""임베딩 창 길이 × 군집 기준값 격자 탐색. 정확도와 함께 '기준값을 조금 움직여도 결과가 같은가'를 본다.

사용법: python window_sweep.py   (프로젝트 루트에서, 워커 venv로)
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker import diarize as dz  # noqa: E402

R = "bench/results"; T = R + "/testset"
CASES = [  # 이름, 오디오, 단어(전사 결과), 정답
    ("conv", f"{T}/conv.wav", f"{R}/diar_conv_n0.json", f"{T}/conv.json"),
    ("dev5", f"{T}/dev5.wav", f"{R}/diar_dev5_n0.json", f"{T}/dev5.json"),
    ("dev5*", "data/recordings/20261130_063817_698293.wav", f"{R}/alt_words_dev5.json", f"{T}/dev5.json"),
    ("test6", f"{T}/test6.wav", f"{R}/diar_test6_n0.json", f"{T}/test6.json"),
    ("test6N", f"{T}/test6_noisy.wav", f"{R}/diar_test6_noisy_n0.json", f"{T}/test6.json"),
]
WINDOWS = [(1.5, 0.75), (2.0, 1.0), (3.0, 1.5)]
THS = [0.6, 0.65, 0.7, 0.75, 0.8]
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


data = []
for name, wav, res, ref in CASES:
    d = json.loads(Path(res).read_text(encoding="utf-8"))
    a, _ = sf.read(wav, dtype="float32")
    data.append((name, a, d.get("result", d)["segments"], json.loads(Path(ref).read_text(encoding="utf-8"))))

for win, hop in WINDOWS:
    dz.WIN, dz.HOP = win, hop
    print(f"\n=== 창 {win}s / 간격 {hop}s ===")
    print(f"{'기준값':<6}" + "".join(f"{n:>13}" for n, *_ in data) + "     평균")
    for th in THS:
        cells, accs = [], []
        for name, a, segs, turns in data:
            lines = dz.diarize(a, segs, 0, th)
            ac = acc(lines, turns); accs.append(ac)
            cells.append(f"{len({l['speaker'] for l in lines})}/{len({t['speaker'] for t in turns})} {ac:5.1%}")
        print(f"{th:<6}" + "".join(f"{c:>13}" for c in cells) + f"   {np.mean(accs):.1%}")
