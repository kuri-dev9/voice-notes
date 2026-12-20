"""웹 서버(컨테이너) API로 전체 흐름을 시험한다: 업로드 → 처리 → 저장 확인 → 재처리 → 비교.

브라우저와 같은 조건이 되도록 webm(opus)으로 올린다. 처리 구간마다 시각을 기록해서
monitor.sh의 자원 기록과 맞춰볼 수 있게 한다.
사용법: python e2e.py <webm> <정답 json> <출력 json> [num_speakers=0]
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import re
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import jiwer
import numpy as np
from scipy.optimize import linear_sum_assignment

WEB = "http://127.0.0.1:8095"
DATA = Path(__file__).resolve().parents[2] / "data"
webm, ref_path, out_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
num_speakers = int(sys.argv[4]) if len(sys.argv) > 4 else 0
turns = json.loads(ref_path.read_text(encoding="utf-8"))
marks = {}


def mark(name):
    marks[name] = round(time.time(), 2)


def req(method, path, body=None, headers=None):
    r = urllib.request.Request(WEB + path, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(r, timeout=600) as res:
        return json.loads(res.read())


def upload(path: Path, fields: dict, mime: str) -> dict:
    b = uuid.uuid4().hex
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    body += (f'--{b}\r\nContent-Disposition: form-data; name="audio"; filename="{path.name}"\r\n'
             f"Content-Type: {mime}\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{b}--\r\n".encode()
    return body, {"Content-Type": f"multipart/form-data; boundary={b}"}


def wait_done(rec_id: str) -> dict:
    while True:
        d = req("GET", f"/api/recordings/{rec_id}")
        if d["status"] == "recorded":  # 녹음은 저장만 된다: "텍스트로 만들기"
            req("POST", f"/api/recordings/{rec_id}/transcribe")
        elif d["status"] == "done" and not d.get("summary") and not d.get("summary_error"):
            req("POST", f"/api/recordings/{rec_id}/summary")
        elif d["status"] in ("done", "error"):
            return d
        time.sleep(0.5)


def norm(s):
    return re.sub(r"[^\w]|_", "", s)


def speaker_acc(lines):
    hyp = sorted({l["speaker"] for l in lines}); ref = sorted({t["speaker"] for t in turns})
    m = np.zeros((len(hyp), len(ref)))
    for l in lines:
        for t in turns:
            ov = min(l["end"], t["end"]) - max(l["start"], t["start"])
            if ov > 0:
                m[hyp.index(l["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return float(m[r, c].sum() / m.sum())


def evaluate(rec_id):
    res = json.loads((DATA / "transcripts" / f"{rec_id}.json").read_text(encoding="utf-8"))
    return {
        "cer": round(jiwer.cer("".join(norm(t["text"]) for t in turns), norm(res["text"])), 4),
        "speaker_acc": round(speaker_acc(res["lines"]), 4),
        "speakers": res["speakers"],
    }


report = {"file": webm.name, "size_mb": round(webm.stat().st_size / 1e6, 2)}

# 0) 실시간 미리보기 엔드포인트: 끝 6초만 전사
body, h = upload(webm, {"model": "preview", "tail_seconds": "6"}, "audio/webm")
t = time.perf_counter()
report["preview"] = {"text": req("POST", "/api/recordings/partial", body, h)["text"],
                     "sec": round(time.perf_counter() - t, 2)}

# 1) 업로드 → 처리
mark("process_start")
body, h = upload(webm, {"num_speakers": num_speakers}, "audio/webm")
t = time.perf_counter()
rec_id = req("POST", "/api/recordings", body, h)["id"]
first = wait_done(rec_id)
report["process"] = {"id": rec_id, "status": first["status"], "error": first.get("error"),
                     "wall_sec": round(time.perf_counter() - t, 2), "meta": {k: v for k, v in first.items()
                                                                            if k not in ("transcript", "summary")}}
mark("process_end")
first_txt = (DATA / "transcripts" / f"{rec_id}.txt").read_text(encoding="utf-8")
report["process"].update(evaluate(rec_id))

# 2) 저장물 확인
report["files"] = {
    p.name: p.stat().st_size for d in ("recordings", "transcripts", "summaries")
    for p in sorted((DATA / d).glob(f"{rec_id}*"))
}
report["files"]["meta.json 항목"] = any(i["id"] == rec_id for i in req("GET", "/api/recordings"))

# 3) 재처리 → 결과 비교
time.sleep(2)
mark("retry_start")
t = time.perf_counter()
req("POST", f"/api/recordings/{rec_id}/retry")
second = wait_done(rec_id)
report["retry"] = {"status": second["status"], "wall_sec": round(time.perf_counter() - t, 2),
                   "same_transcript": second["transcript"] == first_txt}
report["retry"].update(evaluate(rec_id))
mark("retry_end")

report["marks"] = marks
report["transcript_head"] = first_txt.splitlines()[:8]
out_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps({k: v for k, v in report.items() if k != "transcript_head"}, ensure_ascii=False, indent=1))
