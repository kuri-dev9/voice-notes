#!/bin/bash
# 더블클릭으로 voice-notes 켜기 (이 맥에서만 열린다. 휴대폰용 외부 주소는 화면의 [설정]에서 켠다)
cd "$(dirname "$0")" || exit 1
PORT="$(grep -E '^VOICE_NOTES_PORT=' .env 2>/dev/null | cut -d= -f2)"
URL="http://localhost:${PORT:-8095}"
up() { curl -sf -m 5 "$URL/health" 2>/dev/null | grep -q '"worker"'; }
fail() { echo; echo "$1"; read -r -n 1 -p "아무 키나 누르면 끝나요."; echo; exit 1; }

if [ ! -f .env ] || [ ! -f worker/.venv/.installed ]; then
  fail "아직 설치가 끝나지 않았어요. 터미널에서 이 폴더의 ./install.sh 를 실행해 주세요."
fi
# 요약과 번역에 쓰는 Ollama가 꺼져 있으면 켠다
if [ -d /Applications/Ollama.app ] && ! curl -s -m 3 -o /dev/null http://127.0.0.1:11434/api/tags; then open -a Ollama; fi
if up; then  # 이미 켜져 있으면 녹음이 끊기지 않게 다시 켜지 않는다
  ./vn.sh manager start
else
  ./vn.sh start --local || fail "켜지 못했어요. 위 글을 확인해 주세요."
fi
for _ in $(seq 1 60); do up && break; sleep 1; done
up || fail "화면이 열리지 않아요. 터미널에서 ./vn.sh logs 로 까닭을 볼 수 있어요."
open "$URL"
echo
echo "켜졌어요: $URL (이 창은 닫아도 돼요)"
