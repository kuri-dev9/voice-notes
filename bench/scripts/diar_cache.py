"""화자 분리 비교용: 시험 음성마다 워커 정밀 처리(diarize=true)를 한 번 돌려 결과(단어 시각·현재 화자)를 저장한다.
사용법: python diar_cache.py <출력 폴더> <wav>...   (이미 있는 결과는 건너뜀)
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

import requests

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
for w in map(Path, sys.argv[2:]):
    dst = out / f"{w.stem}.json"
    if dst.exists():
        continue
    t0 = time.time()
    with w.open("rb") as f:
        r = requests.post("http://127.0.0.1:8096/transcribe", files={"audio": (w.name, f)},
                          data={"language": "ko", "diarize": "true"}, timeout=1800)
    r.raise_for_status()
    d = r.json()
    d["_sec"] = round(time.time() - t0, 1)
    dst.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    print(w.stem, d["_sec"], "s", d.get("speakers"), "spk", len(d.get("voices") or []), "voices", flush=True)
print("DONE", flush=True)
