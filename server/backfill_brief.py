"""예전 녹음의 짧은 요약(meta.brief) 채우기: 요약 파일이 있고 brief가 없는 녹음만, 요약 글로 gemma4(Ollama)에게 만든다.
받아쓴 글·요약 파일·다른 meta 값은 바꾸지 않는다. 요약이 없는 녹음은 비워 둔다.

컨테이너 안에서 (Ollama 주소가 컨테이너 설정을 따르도록) 녹음·처리가 없을 때 돌린다:
  docker compose exec voice-notes python -m server.backfill_brief [--dry-run]
"""
import json
import os
import sys
import time
from pathlib import Path

from server import summary

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
META = DATA_DIR / "meta.json"


def main(dry: bool) -> None:
    ids = [i["id"] for i in json.loads(META.read_text(encoding="utf-8")) if not i.get("brief")]
    for rec_id in ids:
        path = DATA_DIR / "summaries" / f"{rec_id}.txt"
        if not path.exists():
            print(f"{rec_id}: 요약 없음, 건너뜀")
            continue
        text, title, brief = summary.split(path.read_text(encoding="utf-8"))
        t0 = time.time()
        if not brief:
            brief = summary.brief_from_summary(text)
        print(f"{rec_id}: {time.time() - t0:.1f}초 · {brief}")
        if dry or not brief:
            continue
        # 서버가 그 사이 meta를 바꿨을 수 있어 쓰기 직전에 다시 읽고 brief만 넣는다 (서버와 같은 방식으로 원자적으로 바꿔치기)
        items = json.loads(META.read_text(encoding="utf-8"))
        for i in items:
            if i["id"] == rec_id and not i.get("brief"):
                i["brief"] = brief
                if title and not i.get("summary_title"):
                    i["summary_title"] = title
        tmp = META.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(META)


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
