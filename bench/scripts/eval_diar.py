"""워커(/transcribe, diarize=true)로 대화 음성을 처리해 STT 정확도와 화자 구분 정확도를 잰다.

- CER: 전체 글자 오류율 (공백·문장부호 제외)
- 화자 정확도: 결과 화자 ↔ 정답 화자를 겹친 시간이 최대가 되게 1:1로 짝지은 뒤(헝가리안),
  말한 시간 중 올바른 화자로 표시된 비율. 남는 화자(과분할)에 붙은 시간은 오답.

사용법: python eval_diar.py <wav> <정답 json> [num_speakers=0] [spk_threshold=0] [--save 결과.json]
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

WORKER = "http://127.0.0.1:8096"
args = [a for a in sys.argv[1:] if not a.startswith("--")]
save = sys.argv[sys.argv.index("--save") + 1] if "--save" in sys.argv else None
if save:
    args.remove(save)
wav, ref_path = Path(args[0]), Path(args[1])
num_speakers = int(args[2]) if len(args) > 2 else 0
threshold = float(args[3]) if len(args) > 3 else 0.0


def post(path: Path, fields: dict) -> dict:
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="{path.name}"\r\n'
             f"Content-Type: application/octet-stream\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{WORKER}/transcribe", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=3600) as r:
        return json.loads(r.read())


def norm(s: str) -> str:
    return re.sub(r"[^\w]|_", "", s)


def speaker_accuracy(lines: list[dict], turns: list[dict]) -> float:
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


turns = json.loads(ref_path.read_text(encoding="utf-8"))
started = time.perf_counter()
res = post(wav, {"language": "ko", "diarize": "true", "num_speakers": num_speakers, "spk_threshold": threshold})
wall = time.perf_counter() - started

ref_text = "".join(norm(t["text"]) for t in turns)
cer = jiwer.cer(ref_text, norm(res["text"]))
acc = speaker_accuracy(res["lines"], turns)
summary = {
    "file": wav.name, "num_speakers_hint": num_speakers, "threshold": threshold or "기본",
    "ref_speakers": len({t["speaker"] for t in turns}), "hyp_speakers": res["speakers"],
    "speaker_acc": round(acc, 4), "cer": round(cer, 4),
    "audio_sec": res["duration"], "wall_sec": round(wall, 2), "timing": res["timing"],
}
print(json.dumps(summary, ensure_ascii=False))
if save:
    Path(save).write_text(json.dumps({"summary": summary, "result": res}, ensure_ascii=False, indent=1), encoding="utf-8")
