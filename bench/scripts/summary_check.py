"""로컬 요약(server/summary.py)을 이 Mac에서 바로 돌려 간략·상세 요약과 걸린 시간을 본다. 80분 회의 하나에 6분쯤 걸리고 그동안 GPU를 쓴다.

사용법: OLLAMA_URL=http://localhost:11434 python bench/scripts/summary_check.py <전사 txt 또는 워커 결과 json>... [--out 폴더]
json이면 앱과 같은 방식(화자 2명 이상이면 [화자 N] 줄)으로 전사 글을 만든다.
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from server import sumdoc, summary  # noqa: E402

args = sys.argv[1:]
out = Path(args[args.index("--out") + 1]) if "--out" in args else None
files = [a for i, a in enumerate(args) if a != "--out" and (i == 0 or args[i - 1] != "--out")]
for f in map(Path, files):
    if f.suffix == ".json":
        d = json.loads(f.read_text(encoding="utf-8"))
        text = ("\n".join(f"[화자 {ln['speaker']}] {ln['text']}" for ln in d["lines"]) if d.get("speakers", 0) >= 2
                else d.get("text", "").strip())
    else:
        text = f.read_text(encoding="utf-8")
    day = date(int(f.stem[:4]), int(f.stem[4:6]), int(f.stem[6:8])) if f.stem[:8].isdigit() else None  # 파일 이름이 녹음한 날
    detail = summary.make_detail(text, day=day)
    brief, short = summary.make_brief(detail)
    s = f"# 간략 요약\n\n{sumdoc.to_md(brief)}\n\n짧은 글: {short}\n\n# 상세 요약\n\n{sumdoc.to_md(detail)}"
    info = {"상세": detail["info"], "간략": brief["info"]}
    print(f"===== {f.name}: {json.dumps(info, ensure_ascii=False)}\n{s}\n", flush=True)
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{f.stem}.md").write_text(s, encoding="utf-8")
        (out / f"{f.stem}.info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
