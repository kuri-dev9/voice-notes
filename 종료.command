#!/bin/bash
# 더블클릭으로 voice-notes 끄기. 녹음과 회의 글은 그대로 남는다
cd "$(dirname "$0")" || exit 1
now="$(./vn.sh busy)"
if [ -n "$now" ]; then
  echo "지금 ${now}이에요. 끄면 하던 일이 끊겨요."
  read -r -p "그래도 끌까요? [y/N] " a
  case "$a" in y|Y|yes|ㅛ|네|예) ;; *) echo "끄지 않았어요."; exit 0 ;; esac
fi
if ./vn.sh stop; then
  echo; echo "껐어요. 이 창은 닫아도 돼요."
else
  echo; read -r -n 1 -p "끄지 못했어요. 위 글을 확인해 주세요. 아무 키나 누르면 끝나요."; echo; exit 1
fi
