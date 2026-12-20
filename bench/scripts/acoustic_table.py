"""시험 세트(파일 그대로 / 흉내 낸 소리)를 정밀 처리해 CER·화자 수·목소리 묶음 수를 비교한다.

화자 정답이 없으므로 "파일 그대로"의 정밀 처리 화자를 기준으로 흉내 낸 쪽의 화자 일치율을 잰다.
"인원 맞춤"은 녹음 후 화자 수 선택(/regroup)으로 기준 인원수에 맞춘 결과다.
CER은 사람이 만든 자막 기준이다. 자막은 말을 다듬어 적은 것이라 받아쓰기가 완벽해도 15~20%는 나온다.

사용법: python acoustic_table.py <이름,...> [흉내 낸 세트 폴더 이름=.]   (acoustic/<폴더>/<이름>.wav, clean/<이름>.wav)
결과는 bench/results/acoustic/table_<이름>.json에 저장한다.
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import re
import sys
from pathlib import Path

import jiwer
import numpy as np
import requests
from scipy.optimize import linear_sum_assignment

W = "http://127.0.0.1:8096"
R = Path(__file__).resolve().parents[1] / "results" / "acoustic"
prompt = requests.get("http://127.0.0.1:8095/api/glossary").json()["prompt"]
norm = lambda s: re.sub(r"[^\w]|_", "", s.lower())


def agree(lines, ref_lines):
    hyp = sorted({l["speaker"] for l in lines}); ref = sorted({t["speaker"] for t in ref_lines})
    m = np.zeros((len(hyp), len(ref)))
    for l in lines:
        for t in ref_lines:
            ov = min(l["end"], t["end"]) - max(l["start"], t["start"])
            if ov > 0:
                m[hyp.index(l["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return m[r, c].sum() / m.sum()


def run(wav: Path) -> dict:
    with wav.open("rb") as f:
        return requests.post(f"{W}/transcribe", files={"audio": (wav.name, f)},
                             data={"language": "ko", "diarize": "true", "initial_prompt": prompt}, timeout=600).json()


SIM = R / (sys.argv[2] if len(sys.argv) > 2 else ".")
for name in sys.argv[1].split(","):
    ref = json.loads((R / f"{name}.ref.json").read_text(encoding="utf-8"))
    ref_text = norm(" ".join(t["text"] for t in ref))
    clean, sim = run(R / "clean" / f"{name}.wav"), run(SIM / f"{name}.wav")
    n = clean["speakers"]
    rows = {}
    for label, res in (("파일 그대로", clean), ("흉내 낸 소리", sim)):
        fit = requests.post(f"{W}/regroup", json={"voices": res["voices"], "words": res["words"], "num_speakers": n}).json()
        rows[label] = {
            "cer": round(jiwer.cer(ref_text, norm(res["text"])), 4) if ref_text else None,
            "speakers": res["speakers"], "voices": len(res["voices"]),
            "agree_auto": round(agree(res["lines"], clean["lines"]), 4),
            f"speakers_fit{n}": fit["speakers"], "agree_fit": round(agree(fit["lines"], clean["lines"]), 4),
            "stt_sec": res["timing"]["stt"], "prompt_rejected": res.get("prompt_rejected", 0),
        }
        print(json.dumps({"name": name, "set": label, **rows[label]}, ensure_ascii=False))
    (SIM / f"table_{name}.json").write_text(json.dumps({"base_speakers": n, "rows": rows,
                                                      "clean": clean, "sim": sim}, ensure_ascii=False), encoding="utf-8")
