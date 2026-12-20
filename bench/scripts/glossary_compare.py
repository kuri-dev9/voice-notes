"""용어집 두 개(예: 정리 전 백업 / 지금)로 같은 음성을 정밀 처리해 영어 용어 적중률, CER, 힌트 거부 조각 수를 비교한다.

힌트 문자열은 server/glossary.py의 build_prompt로 만든다 (앱과 같은 규칙). 용어 고치기(GLOSSARY_FIX)를 켰을 때
바꾼 곳 수도 함께 센다. 영어 용어 적중률은 eval_mixed.py와 같은 방식(정답의 영어 토큰이 결과에 영어로 나온 비율).

사용법: python glossary_compare.py <용어집A json> <용어집B json> <wav:정답json> ...
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import collections
import json
import re
import sys
from pathlib import Path

import jiwer
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from server.glossary import build_prompt  # noqa: E402
from server import glossary_fix  # noqa: E402

W = "http://127.0.0.1:8096"
EN = re.compile(r"[A-Za-z][A-Za-z0-9]*")
norm = lambda s: re.sub(r"[^\w]|_", "", s.lower())
terms_of = lambda s: collections.Counter(m.lower() for m in EN.findall(s))


def score(ref: str, hyp: str) -> dict:
    rt, ht = terms_of(ref), terms_of(hyp)
    total = sum(rt.values())
    hit = sum(min(n, ht[t]) for t, n in rt.items())
    return {"용어적중": round(hit / total, 3) if total else None, "영어토큰": total, "cer": round(jiwer.cer(norm(ref), norm(hyp)), 4)}


gl = {name: json.loads(Path(p).read_text(encoding="utf-8"))["terms"] for name, p in (("A", sys.argv[1]), ("B", sys.argv[2]))}
for name in gl:
    print(f"용어집 {name}: {len(gl[name])}개, 힌트 {len(build_prompt(gl[name]))}자")
for spec in sys.argv[3:]:
    wav, ref_path = spec.split(":")
    ref = " ".join(t["text"] for t in json.loads(Path(ref_path).read_text(encoding="utf-8")))
    for name, terms in gl.items():
        with open(wav, "rb") as f:
            r = requests.post(f"{W}/transcribe", files={"audio": (Path(wav).name, f)},
                              data={"language": "ko", "initial_prompt": build_prompt(terms)}, timeout=900).json()
        fixed, hits = glossary_fix.fix(r["text"], glossary_fix.candidates(terms))
        print(json.dumps({"file": Path(wav).stem, "용어집": name, **score(ref, r["text"]),
                          "힌트거부": r.get("prompt_rejected"), "고치기_후": score(ref, fixed),
                          "고친곳": [f"{h['from']}→{h['to']}" for h in hits]}, ensure_ascii=False))
