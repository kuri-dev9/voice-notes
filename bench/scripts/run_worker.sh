#!/usr/bin/env bash
# 워커(/transcribe)로 시험 음성을 전사해 결과를 JSON으로 저장한다. HTTP 경로까지 포함해 실제 사용과 같은 조건.
# 사용법: run_worker.sh <testset 디렉터리> <출력 json> [워커 URL]
set -euo pipefail
[ "${BENCH_ALLOW_MODELS:-}" = 1 ] || { echo "실제 Whisper를 부르는 시험이라 돌리지 않았어요. 사용자가 허락했을 때만 BENCH_ALLOW_MODELS=1 을 붙여 실행하세요." >&2; exit 1; }
testset="$1"; out="$2"; url="${3:-http://127.0.0.1:8096}"
tmp=$(mktemp -d)

call() {  # $1 = wav 경로 → stdout: {"text":..., "elapsed": 벽시계 초}
  local s e body
  s=$(python3 -c 'import time;print(time.perf_counter())')
  body=$(curl -s --fail -F "audio=@$1" -F language=ko -F word_timestamps=true "$url/transcribe")
  e=$(python3 -c 'import time;print(time.perf_counter())')
  python3 -c 'import json,sys;d=json.loads(sys.argv[1]);print(json.dumps({"text":d["text"],"elapsed":round(float(sys.argv[3])-float(sys.argv[2]),3),"segments":d["segments"]},ensure_ascii=False))' "$body" "$s" "$e"
}

for wav in "$testset"/utt/*.wav; do
  call "$wav" > "$tmp/$(basename "$wav" .wav).json"
done
call "$testset/conv.wav" > "$tmp/_conv.json"

python3 - "$tmp" "$out" <<'PY'
import json, sys
from pathlib import Path
tmp, out = Path(sys.argv[1]), Path(sys.argv[2])
utt = {p.stem: json.loads(p.read_text()) for p in tmp.glob("*.json") if p.stem != "_conv"}
for v in utt.values():
    v.pop("segments", None)
conv = json.loads((tmp / "_conv.json").read_text())
out.write_text(json.dumps({"utt": utt, "conv": conv}, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"worker: utt 합계 {sum(u['elapsed'] for u in utt.values()):.1f}초, conv {conv['elapsed']:.1f}초")
PY
rm -rf "$tmp"
