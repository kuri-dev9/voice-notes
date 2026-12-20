"""무음에서 지어낸 조각 거르기 시험: 정밀 처리(앱과 같은 힌트·화자 구분)를 돌려 줄, 화자 수, 버린 조각을 보여 준다.

사용법: python hallucination_check.py <wav> [이전 결과 json] [지금 결과를 저장할 json]
이전 결과(data/transcripts/<id>.json)를 주면 고치기 전 줄과 나란히 보여 준다.
워커를 WORKER_HALLUCINATION_FILTER=0으로 띄우면 거르기 전 결과를 다시 만들 수 있다.
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
from pathlib import Path

import requests

W = "http://127.0.0.1:8096"
prompt = requests.get("http://127.0.0.1:8095/api/glossary").json()["prompt"]


def show(title: str, res: dict) -> None:
    print(f"== {title}: 줄 {len(res['lines'])}개, 화자 {res.get('speakers')}명, 힌트 거부 {res.get('prompt_rejected')}")
    for ln in res["lines"]:
        print(f"  [{ln['start']:6.1f}-{ln['end']:6.1f}] 화자{ln['speaker']}: {ln['text']}")


wav = Path(sys.argv[1])
if len(sys.argv) > 2 and sys.argv[2]:
    show("이전", json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
with wav.open("rb") as f:
    res = requests.post(f"{W}/transcribe", files={"audio": (wav.name, f)},
                        data={"language": "ko", "diarize": "true", "initial_prompt": prompt}, timeout=900).json()
show("지금", res)
print(f"== 버린 조각 {len(res.get('hallucinations', []))}개")
for h in res.get("hallucinations", []):
    print(f"  [{h['start']:6.1f}-{h['end']:6.1f}] {h['reason']}: {h['text']}")
if len(sys.argv) > 3:
    Path(sys.argv[3]).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
