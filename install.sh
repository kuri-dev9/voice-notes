#!/usr/bin/env bash
# voice-notes 설치. Apple Silicon 맥에서 필요한 것을 찾아 없는 것만 설치하고 켠다.
#   한 줄로:        curl -fsSL https://raw.githubusercontent.com/kuri-dev9/voice-notes/gpu-worker/install.sh | bash
#   받은 폴더에서:  ./install.sh
#   준비 상태만:    ./install.sh --check   (아무것도 바꾸지 않는다)
# 다시 실행해도 된다: 있는 것은 건너뛰고 끊긴 곳부터 이어서 한다. 이미 있는 프로그램, .env, data/는 바꾸지 않는다.
# 맥에 든 bash 3.2로 돈다. 파이프로 받는 도중 끊겨도 반만 실행되지 않게 모두 함수에 넣고 맨 끝에서 부른다.
set -euo pipefail

BRANCH="${VN_BRANCH:-gpu-worker}"
REPO="${VN_REPO:-https://github.com/kuri-dev9/voice-notes.git}"
PY_WANT=3.13                # vn.sh의 PY_WANT와 같게
MIN_MACOS=14                # torch·mlx 패키지와 OrbStack·Ollama가 모두 되는 가장 낮은 버전
BREW_PREFIX="${VN_BREW_PREFIX:-/opt/homebrew}"
APPS="${VN_APPS:-/Applications}"
export VN_PATHS="${VN_PATHS:-$BREW_PREFIX/bin:/usr/local/bin:$HOME/.orbstack/bin}"
export PATH="$PATH:$VN_PATHS"
# 있는 프로그램을 올리거나 지우지 않게
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_UPGRADE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 HOMEBREW_NO_ENV_HINTS=1

# worker/diarize.py의 CAMPP_URL, worker/hallucination.py의 VAD_URL과 같게
SPK_URL=https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx
SPK_FILE=data/worker/models/spk/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx
VAD_URL=https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
VAD_FILE=data/worker/models/silero/silero_vad.onnx
APPLE_BIN=data/worker/bin/apple_stt_stream

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die()  { printf '\n%s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# 파이프로 실행하면 표준 입력은 이 스크립트 자신이라 키보드는 /dev/tty에서 읽는다
ask() {
  local a=""
  ( : </dev/tty ) 2>/dev/null || die "질문에 답할 터미널이 없어요. 터미널 앱에서 실행해 주세요."
  printf '%s [y/N] ' "$1" >/dev/tty
  IFS= read -r a </dev/tty || true
  case "$a" in y|Y|yes|YES|Yes|ㅛ|네|예) return 0 ;; *) return 1 ;; esac
}

env_value() {  # .env에 적힌 값 (없으면 둘째 인자)
  local v=""
  [ -n "$DIR" ] && [ -f "$DIR/.env" ] && v=$(grep -E "^$1=" "$DIR/.env" | tail -1 | cut -d= -f2- || true)
  printf '%s' "${v:-$2}"
}

# ---------- 살펴보기 (아무것도 바꾸지 않는다) ----------
find_dir() {
  local here=""
  if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  fi
  if [ -n "$here" ] && [ -f "$here/vn.sh" ] && [ -f "$here/worker/requirements.txt" ]; then
    DIR="$here"
  else
    DIR="${VN_DIR:-$HOME/voice-notes}"
  fi
}

tools_ok()  { xcode-select -p >/dev/null 2>&1 && xcrun -f swiftc >/dev/null 2>&1; }  # /usr/bin/swiftc는 도구가 없어도 있다
python_ok() {
  [ -x "$DIR/worker/.venv/bin/pip" ] || have "python$PY_WANT" || [ -x "$BREW_PREFIX/opt/python@$PY_WANT/bin/python$PY_WANT" ]
}
packages_ok() { [ -f "$DIR/worker/.venv/.installed" ] && [ ! "$DIR/worker/requirements.txt" -nt "$DIR/worker/.venv/.installed" ]; }
ollama_up() { curl -sf -m 5 http://127.0.0.1:11434/api/tags 2>/dev/null; }
gemma_ok()  { ollama_up | grep -qF "\"$GEMMA\""; }
apple_ko()  { "$DIR/$APPLE_BIN" --locales 2>/dev/null | grep -o '"installed":\[[^]]*\]' | grep -qE 'ko[-_]KR'; }
server_up() { curl -sf -m 5 "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"worker"'; }

whisper() {  # whisper check | whisper get. 받기만 하고 모델을 올리지 않는다. 끊기면 이어서 받는다
  [ -e "$WHISPER" ] && return 0
  local home
  home=$(env_value WORKER_HF_HOME "")
  [ -z "$home" ] || export HF_HOME="$home"
  "$DIR/worker/.venv/bin/python" -B -c '
import sys
from huggingface_hub import snapshot_download
snapshot_download(sys.argv[1], local_files_only=sys.argv[2] == "check")' "$WHISPER" "$1"
}

# 포트를 쓰는 프로그램이 이 폴더의 voice-notes가 아니면 알린다
check_ports() {
  local p pid who mine
  BAD_PORTS=""
  for p in "$MPORT" "$PORT" "$WPORT"; do
    pid=$(lsof -nP -iTCP:"$p" -sTCP:LISTEN -t 2>/dev/null | head -1 || true)
    [ -n "$pid" ] || continue
    mine=""
    if [ "$p" = "$PORT" ]; then
      server_up && [ -d "$DIR/data" ] && mine=1
    elif [ "$pid" = "$(cat "$DIR/data/worker/manager.pid" 2>/dev/null || true)" ] || [ "$pid" = "$(cat "$DIR/data/worker/worker.pid" 2>/dev/null || true)" ]; then
      mine=1
    fi
    [ -z "$mine" ] || continue
    who=$(ps -o comm= -p "$pid" 2>/dev/null | sed 's|.*/||' || true)
    BAD_PORTS="$BAD_PORTS $p(${who:-모르는 프로그램})"
  done
}

line() { printf '  [%s] %s%s\n' "$1" "$2" "${3:+ - $3}"; }
# 없는 것을 적어 둔다: 이름, 받는 크기(MB), 설치 뒤 차지할 크기(MB), 보일 이름
need() {
  NEED="$NEED $1"
  GET_MB=$((GET_MB + $2)); USE_MB=$((USE_MB + $3))
  line "없음" "$4" "받을 크기 약 $(size "$2")"
}
size() { if [ "$1" -ge 1000 ]; then printf '%d.%dGB' $(($1 / 1000)) $(($1 % 1000 / 100)); else printf '%dMB' "$1"; fi; }
needs() { case " $NEED " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

look_mac() {
  local at
  [ "$(uname -s)" = Darwin ] || die "맥에서만 설치할 수 있어요. Windows나 휴대폰에서는 설치하지 말고, 설치한 맥의 외부 주소로 접속해 쓰세요."
  [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] \
    || die "Apple Silicon 맥(M1 이후)에서만 설치할 수 있어요. 이 맥은 Intel이라 받아쓰기와 번역 모델이 돌지 않아요. 아무것도 설치하지 않았어요."
  [ "$(uname -m)" = arm64 ] \
    || die "터미널이 Rosetta(Intel 방식)로 열려 있어요. Finder에서 터미널 앱의 [정보 가져오기] → 'Rosetta를 사용하여 열기'를 끄고 다시 실행해 주세요."
  MACOS=$(sw_vers -productVersion); MAJOR=${MACOS%%.*}
  [ "$MAJOR" -ge "$MIN_MACOS" ] || die "macOS $MIN_MACOS 이상이어야 해요 (지금 $MACOS). [시스템 설정] → [일반] → [소프트웨어 업데이트]에서 올린 뒤 다시 실행해 주세요. 아무것도 설치하지 않았어요."
  MEM=$(($(sysctl -n hw.memsize) / 1073741824))
  at="$DIR"
  while [ ! -d "$at" ]; do at=$(dirname "$at"); done
  FREE_MB=$(($(df -Pk "$at" | awk 'NR==2{print $4}') / 1000))
}

look() {
  look_mac
  GEMMA=$(env_value OLLAMA_MODEL gemma4:12b); WHISPER=$(env_value WORKER_WHISPER_MODEL mlx-community/whisper-large-v3-turbo)
  PORT=$(env_value VOICE_NOTES_PORT 8095); MPORT=$(env_value MANAGER_PORT 8094); WPORT=$(env_value WORKER_PORT 8096)
  NEED=""; GET_MB=0; USE_MB=2000  # 여유: Docker 이미지와 녹음

  say "이 맥: Apple Silicon, macOS $MACOS, 메모리 ${MEM}GB, 남은 용량 $(size "$FREE_MB")"
  say "설치 폴더: $DIR"
  say ""
  if tools_ok; then line "있음" "개발 도구" ""; else need tools 1000 3000 "개발 도구"; fi
  if have brew; then line "있음" "Homebrew" ""; else need brew 100 300 "Homebrew"; fi
  if have docker; then
    if docker info >/dev/null 2>&1; then line "있음" "Docker" "켜져 있음"; else line "있음" "Docker" "꺼져 있음 (설치할 때 켜요)"; fi
  elif [ -d "$APPS/OrbStack.app" ] || [ -d "$APPS/Docker.app" ]; then line "있음" "Docker" "꺼져 있음 (설치할 때 켜요)"
  else need docker 470 1500 "Docker (OrbStack)"; fi
  if python_ok; then line "있음" "Python $PY_WANT" ""; else need python 50 200 "Python $PY_WANT"; fi
  if have ffmpeg; then line "있음" "ffmpeg" ""; else need ffmpeg 100 300 "ffmpeg"; fi
  if have cloudflared; then line "있음" "cloudflared" ""; else need cloudflared 20 60 "cloudflared (휴대폰 접속)"; fi
  if have ollama || [ -d "$APPS/Ollama.app" ]; then line "있음" "Ollama" ""; else need ollama 240 700 "Ollama"; fi
  if ollama_up >/dev/null; then
    if gemma_ok; then line "있음" "$GEMMA" ""; else need gemma 7700 7700 "$GEMMA (번역·요약)"; fi
  elif needs ollama; then need gemma 7700 7700 "$GEMMA (번역·요약)"
  else
    NEED="$NEED gemma"; GET_MB=$((GET_MB + 7700)); USE_MB=$((USE_MB + 7700))
    line "모름" "$GEMMA (번역·요약)" "Ollama가 꺼져 있어 확인하지 못했어요. 없으면 약 7.7GB"
  fi
  if packages_ok; then line "있음" "받아쓰기 패키지" ""; else need packages 420 1700 "받아쓰기 패키지"; fi
  if packages_ok && whisper check >/dev/null 2>&1; then line "있음" "Whisper" ""; else need whisper 1600 1600 "Whisper"; fi
  if [ -s "$DIR/$SPK_FILE" ] && [ -s "$DIR/$VAD_FILE" ]; then line "있음" "화자·말소리 모델" ""; else need onnx 29 29 "화자·말소리 모델"; fi
  if [ "$MAJOR" -lt 26 ]; then
    line "안 됨" "Apple 받아쓰기" "macOS 26부터 돼요. 대신 Whisper로 받아써요 (글이 조금 늦고 발열이 더 있어요)"
  elif [ -x "$DIR/$APPLE_BIN" ] && apple_ko; then line "있음" "Apple 받아쓰기 한국어" ""
  else NEED="$NEED apple"; line "없음" "Apple 받아쓰기 한국어" "macOS가 언어 파일을 받아요 (크기는 macOS가 정함)"; fi

  check_ports
  if [ -n "$BAD_PORTS" ]; then line "막힘" "포트" "다른 프로그램이 쓰고 있어요:$BAD_PORTS"; else line "좋음" "포트" "$MPORT, $PORT, $WPORT"; fi
  if server_up && [ -d "$DIR/data" ]; then line "켜짐" "voice-notes" "http://localhost:$PORT"; fi
}

# ---------- 설치 ----------
stop_if_bad() {
  if [ -n "$BAD_PORTS" ]; then
    die "포트를 다른 프로그램이 쓰고 있어요:$BAD_PORTS
그 프로그램을 끄고 다시 실행해 주세요. 다른 폴더에 설치한 voice-notes라면 메뉴 막대 앱의 [끄기]나 그 폴더의 ./vn.sh stop 으로 끄면 돼요. 아무것도 설치하지 않았어요."
  fi
  if [ -z "$NEED" ]; then return 0; fi
  if [ "$FREE_MB" -lt "$USE_MB" ]; then
    die "남은 용량이 모자라요. $(size "$USE_MB") 넘게 필요한데 $(size "$FREE_MB") 남았어요. 파일을 정리하고 다시 실행해 주세요. 아무것도 설치하지 않았어요."
  fi
}

install_tools() {
  local i
  step "개발 도구 설치"
  say "창이 뜨면 [설치]를 누르고 약관에 동의해 주세요. 끝날 때까지 기다릴게요 (10분 넘게 걸릴 수 있어요)."
  xcode-select --install >/dev/null 2>&1 || true
  for i in $(seq 1 "${VN_TOOLS_WAIT:-720}"); do
    tools_ok && return 0
    sleep 5
  done
  die "개발 도구가 아직 설치되지 않았어요. 설치가 끝난 뒤 다시 실행하면 이어서 해요."
}

install_brew() {
  local f
  step "Homebrew 설치"
  say "Homebrew 공식 설치 프로그램을 실행해요. 맥 로그인 비밀번호를 물으면 입력해 주세요 (화면에는 보이지 않아요)."
  f=$(mktemp "${TMPDIR:-/tmp}/vn_brew.XXXXXX")
  curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$f" || die "Homebrew를 받지 못했어요. 인터넷을 확인하고 다시 실행해 주세요."
  /bin/bash "$f" </dev/tty || { rm -f "$f"; die "Homebrew를 설치하지 못했어요. https://brew.sh 의 안내대로 설치한 뒤 다시 실행해 주세요. (관리자 계정이 필요해요)"; }
  rm -f "$f"
  hash -r
  have brew || die "Homebrew를 찾지 못했어요. 터미널을 새로 열고 다시 실행해 주세요."
}

brew_get() {  # brew_get <보일 이름> <brew install 인자...>
  local name="$1"
  shift
  step "$name 설치"
  brew install "$@" </dev/null || die "$name 을(를) 설치하지 못했어요. 위 오류를 확인하고 다시 실행하면 이어서 해요."
  hash -r
}

get_code() {
  if [ -f "$DIR/vn.sh" ] && [ -f "$DIR/worker/requirements.txt" ]; then
    return 0
  fi
  if [ -e "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
    die "$DIR 에 다른 파일이 있어요. 그 폴더를 옮기거나, VN_DIR=다른폴더 를 정해 다시 실행해 주세요."
  fi
  step "voice-notes 받기"
  rm -rf "$DIR.installing"  # 받다가 끊긴 것
  git clone -q --branch "$BRANCH" "$REPO" "$DIR.installing" </dev/null || die "voice-notes를 받지 못했어요. 인터넷을 확인하고 다시 실행해 주세요."
  [ ! -d "$DIR" ] || rmdir "$DIR"
  mv "$DIR.installing" "$DIR"
}

start_ollama() {
  local i
  ollama_up >/dev/null && return 0
  if [ -d "$APPS/Ollama.app" ]; then
    open -a Ollama || true
  else
    nohup ollama serve >/dev/null 2>&1 </dev/null &
  fi
  for i in $(seq 1 60); do
    ollama_up >/dev/null && return 0
    sleep 1
  done
  return 1
}

fetch() {  # 다 받은 뒤에만 제자리에 놓는다
  [ -s "$2" ] && return 0
  mkdir -p "$(dirname "$2")"
  curl -fL --retry 3 --progress-bar -o "$2.part" "$1" || return 1
  mv "$2.part" "$2"
}

get_gemma() {
  step "$GEMMA 받기 (번역·요약)"
  if ! start_ollama; then
    LATER="$LATER
- Ollama가 켜지지 않아 $GEMMA 을(를) 받지 못했어요. Ollama 앱을 한 번 열고 ./install.sh 를 다시 실행해 주세요. 그 전에는 요약과 번역이 안 돼요."
    return 0
  fi
  gemma_ok && { say "이미 있어요."; return 0; }
  ollama pull "$GEMMA" </dev/null || LATER="$LATER
- $GEMMA 을(를) 다 받지 못했어요. ./install.sh 를 다시 실행하면 이어서 받아요. 그 전에는 요약과 번역이 안 돼요."
}

get_apple_ko() {
  local why="" sdk
  step "Apple 받아쓰기 한국어 준비"
  if [ ! -x "$DIR/$APPLE_BIN" ]; then
    sdk=$(xcrun --sdk macosx --show-sdk-version 2>/dev/null || echo "?")
    LATER="$LATER
- Apple 받아쓰기 도우미를 만들지 못해 Whisper로 받아써요 (개발 도구의 macOS SDK $sdk, 26 이상 필요). [소프트웨어 업데이트]에서 Command Line Tools를 올리고 ./install.sh 를 다시 실행해 주세요."
    return 0
  fi
  apple_ko && { say "이미 있어요."; return 0; }
  say "macOS가 한국어 받아쓰기 파일을 받는 중이에요 (몇 분 걸릴 수 있어요)."
  why=$("$DIR/$APPLE_BIN" --install ko-KR 2>&1 </dev/null || true)
  apple_ko || LATER="$LATER
- Apple 받아쓰기 한국어 파일을 받지 못해 Whisper로 받아써요. ./install.sh 를 다시 실행하면 한 번 더 받아 봐요. (${why:-까닭을 알 수 없어요})"
}

start_app() {
  local i health=""
  step "켜기"
  if server_up; then
    say "이미 켜져 있어요. 하던 일이 끊기지 않게 다시 켜지 않아요."
    ./vn.sh manager start </dev/null
  else
    ./vn.sh start --local </dev/null || die "켜지 못했어요. 위 오류를 확인하고 ./install.sh 를 다시 실행해 주세요."
  fi
  for i in $(seq 1 60); do
    server_up && break
    sleep 1
  done
  server_up || die "화면이 열리지 않아요. $DIR 에서 ./vn.sh logs 로 까닭을 볼 수 있어요."
  for i in $(seq 1 10); do
    health=$(curl -s -m 5 "http://127.0.0.1:$PORT/health" || true)
    case "$health" in *'"usable":true'*) return 0 ;; esac
    sleep 1
  done
  LATER="$LATER
- 화면은 열리지만 받아쓰기 프로그램을 켤 수 없는 상태예요. 메뉴 막대 앱에서 [끄기] 다음 [켜기]를 눌러 보고, 그래도 안 되면 data/worker/manager.log 를 확인해 주세요."
}

main() {
  local mode="${1:-}" had_ollama
  case "$mode" in
    ""|--check) ;;
    *) say "사용법: ./install.sh [--check]"; [ "$mode" = --help ] || [ "$mode" = -h ] || exit 1; exit 0 ;;
  esac
  LATER=""
  find_dir
  look

  if [ "$mode" = --check ]; then
    say ""
    if [ -n "$BAD_PORTS" ]; then say "결과: 포트를 쓰는 프로그램을 끄면 설치할 수 있어요."; exit 1; fi
    if [ -z "$NEED" ]; then say "결과: 모두 준비돼 있어요."; exit 0; fi
    say "결과: 없는 것을 모두 받으면 약 $(size "$GET_MB"), 필요한 빈 공간은 약 $(size "$USE_MB")예요."
    if [ "$FREE_MB" -lt "$USE_MB" ]; then say "남은 용량이 모자라요."; exit 1; fi
    say "아무것도 바꾸지 않았어요. 설치하려면 ./install.sh 를 실행하세요."
    exit 0
  fi

  if needs gemma && [ "$MEM" -le 16 ]; then
    say ""
    say "메모리가 ${MEM}GB라 $GEMMA (실행할 때 약 8GB 사용)가 느리거나 맥 전체가 버벅일 수 있어요."
    say "받지 않아도 녹음과 받아쓰기는 돼요. 요약은 나중에 [설정] → [AI 연결]에서 Claude나 Codex로도 할 수 있어요."
    had_ollama=yes; if needs ollama; then had_ollama=no; fi
    if ! ask "그래도 $GEMMA 을(를) 받을까요?"; then
      NEED=" $(printf '%s ' $NEED | sed -e 's/gemma //' -e 's/ollama //')"
      GET_MB=$((GET_MB - 7700)); USE_MB=$((USE_MB - 7700))
      if [ "$had_ollama" = no ]; then GET_MB=$((GET_MB - 240)); USE_MB=$((USE_MB - 700)); fi
      LATER="$LATER
- $GEMMA 을(를) 받지 않아 이 맥에서는 요약과 번역이 안 돼요. 마음이 바뀌면 ./install.sh 를 다시 실행하세요."
    fi
  fi
  stop_if_bad
  NEED=$(printf '%s' "$NEED" | sed 's/ *$//')

  if [ -n "$NEED" ]; then
    say ""
    say "위에서 '없음'으로 나온 것을 설치해요. 받는 크기는 모두 약 $(size "$GET_MB")예요."
    say "이미 있는 프로그램은 올리거나 바꾸지 않아요."
    ask "설치할까요?" || die "설치하지 않았어요. 바뀐 것은 없어요."
  fi

  if needs tools; then install_tools; fi
  if ! have brew && { needs brew || needs docker || needs python || needs ffmpeg || needs cloudflared || needs ollama; }; then install_brew; fi
  if needs docker; then brew_get "OrbStack (Docker)" --cask orbstack; fi
  if needs python; then brew_get "Python $PY_WANT" "python@$PY_WANT"; fi
  if needs ffmpeg; then brew_get "ffmpeg" ffmpeg; fi
  if needs cloudflared; then brew_get "cloudflared" cloudflared; fi
  if needs ollama; then brew_get "Ollama" --cask ollama-app; fi

  get_code
  cd "$DIR"
  if [ ! -f .env ]; then cp .env.example .env; fi
  mkdir -p data

  step "Docker 확인"
  ./vn.sh docker </dev/null || die "Docker를 켠 뒤 다시 실행하면 이어서 해요."
  docker compose version >/dev/null 2>&1 || die "docker compose가 없어요. 쓰는 Docker를 최신으로 올리거나 compose 플러그인을 설치한 뒤 다시 실행해 주세요."
  say "켜져 있어요."

  step "받아쓰기 패키지 준비 (처음에는 몇 분 걸려요)"
  ./vn.sh worker setup </dev/null || die "패키지를 설치하지 못했어요. 인터넷을 확인하고 다시 실행하면 이어서 해요."
  step "Whisper 받기"
  whisper check >/dev/null 2>&1 || whisper get </dev/null >/dev/null || die "Whisper를 다 받지 못했어요. 다시 실행하면 이어서 받아요."
  step "화자·말소리 모델 받기"
  fetch "$SPK_URL" "$SPK_FILE" && fetch "$VAD_URL" "$VAD_FILE" || die "모델을 다 받지 못했어요. 다시 실행하면 이어서 해요."
  if needs gemma; then get_gemma; fi
  if [ "$MAJOR" -ge 26 ]; then get_apple_ko; fi

  start_app
  step "메뉴 막대 앱 넣기"
  ./vn.sh app </dev/null || LATER="$LATER
- 메뉴 막대 앱을 넣지 못했어요. $DIR 에서 ./vn.sh app 을 다시 실행해 주세요. 그동안은 ./vn.sh start --local 과 ./vn.sh stop 으로 켜고 꺼요."
  open "http://localhost:$PORT" || true

  say ""
  say "설치가 끝났어요: http://localhost:$PORT"
  say "- 화면 맨 위 메뉴 막대의 마이크 아이콘에서 켜고 끄고, 휴대폰 QR도 볼 수 있어요."
  say "- 맥을 다시 켰을 때는 Launchpad나 Spotlight에서 'Voice Notes'를 열어 [이 맥에서 녹음·번역]을 눌러 주세요. 메뉴에서 '맥을 켤 때 자동 실행'을 켜 두면 저절로 돼요."
  say "- 처음 녹음할 때 브라우저가 마이크를 물으면 [허용]을 눌러 주세요."
  say "- 휴대폰이나 Windows에서는 메뉴 막대의 [휴대폰에서 녹음·번역]으로 접속해요. 처음에는 비밀번호를 먼저 정해요."
  if [ -n "$LATER" ]; then
    say ""
    say "확인이 필요한 것:$LATER"
  fi
}

{ main "$@"; exit $?; }
