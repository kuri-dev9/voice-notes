"""녹음 후 화자 수 변경(/api/recordings/{id}/speakers) 확인.

웹 API로 음성을 올려 정밀 처리가 끝나길 기다린 뒤, 화자 수를 차례로 바꿔 가며
걸린 시간, 화자 수, (정답이 있으면) 화자 정확도를 출력한다. 끝나면 시험 녹음을 지운다.

사용법: python regroup_check.py <wav> <정답 json> <화자 수 목록, 예: 3,2,0> [--pre 녹음 전 화자 수] [--keep]
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))
WEB = "http://127.0.0.1:8095"
DATA = Path(__file__).resolve().parents[2] / "data"


def speaker_accuracy(lines, turns):
    import numpy as np
    from scipy.optimize import linear_sum_assignment
    hyp = sorted({ln["speaker"] for ln in lines})
    ref = sorted({t["speaker"] for t in turns})
    m = np.zeros((len(hyp), len(ref)))
    for ln in lines:
        for t in turns:
            ov = min(ln["end"], t["end"]) - max(ln["start"], t["start"])
            if ov > 0:
                m[hyp.index(ln["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return m[r, c].sum() / m.sum()


def lines_of(rec_id):
    return json.loads((DATA / "transcripts" / f"{rec_id}.json").read_text(encoding="utf-8"))["lines"]


def cleanup(rec_id):
    for d in ("recordings", "transcripts", "summaries"):
        for p in (DATA / d).glob(f"{rec_id}*"):
            p.unlink()
    meta = DATA / "meta.json"
    items = [i for i in json.loads(meta.read_text(encoding="utf-8")) if i["id"] != rec_id]
    meta.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


wav, ref = Path(sys.argv[1]), Path(sys.argv[2])
counts = [int(x) for x in sys.argv[3].split(",") if x]
pre = int(sys.argv[sys.argv.index("--pre") + 1]) if "--pre" in sys.argv else 0
turns = json.loads(ref.read_text(encoding="utf-8"))

with wav.open("rb") as f:
    rec_id = requests.post(f"{WEB}/api/recordings", files={"audio": (wav.name, f, "audio/wav")},
                           data={"num_speakers": pre}).json()["id"]
t0 = time.time()
while (d := requests.get(f"{WEB}/api/recordings/{rec_id}").json())["status"] not in ("done", "error"):
    if d["status"] == "recorded":  # 녹음은 저장만 된다: "텍스트로 만들기"
        requests.post(f"{WEB}/api/recordings/{rec_id}/transcribe")
    time.sleep(1)
print(json.dumps({"step": f"정밀 처리 (녹음 전 {pre or '자동'})", "status": d["status"], "sec": round(time.time() - t0, 1),
                  "speakers": d.get("speakers"), "num_speakers": d.get("num_speakers"), "voices": d.get("voices"),
                  "acc": round(speaker_accuracy(lines_of(rec_id), turns), 4)}, ensure_ascii=False))
try:
    for n in counts:
        t = time.time()
        r = requests.post(f"{WEB}/api/recordings/{rec_id}/speakers", data={"num_speakers": n})
        sec = time.time() - t
        if not r.ok:
            print(json.dumps({"step": f"화자 수 {n}", "error": r.status_code, "detail": r.text[:200]}, ensure_ascii=False))
            continue
        d = r.json()
        print(json.dumps({"step": f"화자 수 {n}", "sec": round(sec, 3), "speakers": d["speakers"],
                          "num_speakers": d.get("num_speakers"), "status": d["status"],
                          "txt_head": (d["transcript"] or "")[:40],
                          "acc": round(speaker_accuracy(lines_of(rec_id), turns), 4)}, ensure_ascii=False))
finally:
    if "--keep" not in sys.argv:
        cleanup(rec_id)
