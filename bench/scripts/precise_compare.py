"""정밀 처리(/transcribe, 앱과 같은 힌트·화자 구분)를 여러 음성에 돌려 처리 시간, CER, 영어 용어 적중, 화자 수를 json으로 남긴다.
워커 설정(WORKER_PRECISE_VAD 등)을 바꿔 두 번 돌리고 비교한다.
사용법: python precise_compare.py <결과 json> <이름=wav[:정답json]> ...
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import collections
import json
import re
import sys
import time
from pathlib import Path

import jiwer
import requests

W = "http://127.0.0.1:8096"
prompt = requests.get("http://127.0.0.1:8095/api/glossary").json()["prompt"]
EN = re.compile(r"[A-Za-z][A-Za-z0-9]*")
norm = lambda s: re.sub(r"[^\w]|_", "", s.lower())


def term_hit(ref: str, hyp: str):
    rt = collections.Counter(m.lower() for m in EN.findall(ref))
    ht = collections.Counter(m.lower() for m in EN.findall(hyp))
    total = sum(rt.values())
    return round(sum(min(n, ht[t]) for t, n in rt.items()) / total, 3) if total else None


out = {}
for spec in sys.argv[2:]:
    name, rest = spec.split("=", 1)
    wav, _, ref_path = rest.partition(":")
    t0 = time.perf_counter()
    with open(wav, "rb") as f:
        r = requests.post(f"{W}/transcribe", files={"audio": (Path(wav).name, f)},
                          data={"language": "ko", "diarize": "true", "initial_prompt": prompt}, timeout=3600).json()
    row = {"sec": round(time.perf_counter() - t0, 1), "audio_sec": r["duration"], "stt": r["timing"]["stt"],
           "speakers": r.get("speakers"), "lines": len(r["lines"]), "chars": len(norm(r["text"])),
           "dropped": len(r.get("hallucinations") or []),
           "regions_sec": None if r.get("vad_regions") is None else round(sum(b - a for a, b in r["vad_regions"]), 1),
           "text": r["text"]}
    if ref_path:
        ref = " ".join(t["text"] for t in json.loads(Path(ref_path).read_text(encoding="utf-8")))
        row["cer"] = round(jiwer.cer(norm(ref), norm(r["text"])), 4) if norm(ref) else None
        row["term_hit"] = term_hit(ref, r["text"])
    out[name] = row
    print(name, {k: v for k, v in row.items() if k != "text"}, flush=True)
Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
