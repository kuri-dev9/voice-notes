#!/usr/bin/env bash
# voice-notes 운영 헬퍼. 이 디렉터리에서 실행한다.
set -euo pipefail

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SELF="$(pwd)/$(basename "${BASH_SOURCE[0]}")"
# 메뉴 막대 앱에서 켜거나 새로 설치한 직후에는 Homebrew와 OrbStack의 명령이 PATH에 없을 수 있다. 뒤에 붙여 쓰던 것이 먼저다
export PATH="$PATH:${VN_PATHS:-/opt/homebrew/bin:/usr/local/bin:$HOME/.orbstack/bin}"

PORT="$(grep -E '^VOICE_NOTES_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-8095}"

TUNNEL_LOG=/tmp/vn_cf_tunnel.log
TUNNEL_PID_FILE=/tmp/vn_cf_tunnel.pid
# 터널 감시: 주소가 죽으면 새로 띄운다 (임시 터널이라 주소가 바뀐다)
WATCH_LOG=/tmp/vn_cf_watch.log
WATCH_PID_FILE=/tmp/vn_cf_watch.pid
# 설정 화면이 지금 외부 주소를 보여 줄 수 있게 적어 둔다 (끄면 지운다). 비밀번호는 설정 화면에서 정한다
TUNNEL_FILE=data/tunnel.json
AUTH_FILE=data/auth.json
WATCH_SEC="${VN_WATCH_SEC:-30}"  # 확인 간격(초). 시험할 때만 줄인다
GRACE_SEC="${VN_GRACE_SEC:-180}"  # 새 주소가 퍼지기를 기다리는 시간(초). 그 전에는 안 열려도 바꾸지 않는다

# 추론 워커: Docker는 Mac GPU에 접근할 수 없어서 모델 추론만 macOS에서 직접 실행한다.
# 127.0.0.1에만 열고, 컨테이너는 host.docker.internal로 접근한다.
WORKER_PORT="$(grep -E '^WORKER_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
WORKER_PORT="${WORKER_PORT:-8096}"
WORKER_DIR=data/worker
WORKER_LOG="$WORKER_DIR/worker.log"
WORKER_PID_FILE="$WORKER_DIR/worker.pid"
WORKER_VENV=worker/.venv
PY_WANT=3.13  # worker/requirements.txt의 버전들이 실제로 도는 Python. 바꾸면 install.sh도 함께

# 관리 프로그램(manager.py): 설정 화면의 [켜기]·[끄기]를 받아 워커와 터널을 이 스크립트로 켜고 끈다
MANAGER_PORT="$(grep -E '^MANAGER_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
MANAGER_PORT="${MANAGER_PORT:-8094}"
MANAGER_LOG="$WORKER_DIR/manager.log"
MANAGER_PID_FILE="$WORKER_DIR/manager.pid"

# 주소가 나오면 출력한다. cloudflared가 먼저 죽으면(429 등) 기다리지 않고 빈 값으로 끝낸다.
wait_for_url() {
  local pid
  pid=$(cat "$TUNNEL_PID_FILE" 2>/dev/null || true)
  for i in $(seq 1 30); do
    url=$(grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' "$TUNNEL_LOG" 2>/dev/null | head -1)
    if [ -n "$url" ]; then
      echo "$url"
      return 0
    fi
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
      break
    fi
    sleep 1
  done
  echo ""
}

# 적어 둔 pid가 정말 그 프로그램인지 명령까지 본다 (맥을 다시 켜면 같은 번호를 다른 프로그램이 쓸 수 있다)
is_running() {
  local pid
  pid=$(cat "$1" 2>/dev/null) || return 1
  [ -n "$pid" ] && ps -ww -o command= -p "$pid" 2>/dev/null | grep -qF "$2"
}

worker_running() {
  is_running "$WORKER_PID_FILE" "worker.app:app"
}

# 워커는 쓸 때만 켠다(웹 서버가 관리 프로그램에 시킨다). 설정에서 "쓸 때만 켜기"를 껐을 때만 미리 켠다
prepare_worker() {
  if grep -q '"worker_auto": *false' data/settings.json 2>/dev/null; then
    start_worker
  else
    setup_worker
  fi
}

# 낮은 우선순위(nice)로 켜면 거기서 켜는 워커도 내내 느리다. 한번 낮아지면 올릴 수 없어서 알리기만 한다
warn_nice() {
  local n
  n=$(ps -o nice= -p $$ | tr -d ' ')
  [ "${n:-0}" -le 0 ] || echo "주의: 낮은 우선순위(nice $n)로 실행했어요. 받아쓰기가 느려질 수 있으니 nice 없이 다시 켜 주세요." >&2
}

# 맞는 버전의 Python을 찾는다. /usr/bin/python3은 3.9이고, 개발 도구가 없으면 설치 창을 띄우므로 부르지 않는다
find_python() {
  local p
  for p in "python$PY_WANT" /opt/homebrew/opt/python@$PY_WANT/bin/python$PY_WANT python3; do
    p=$(command -v "$p" 2>/dev/null) || continue
    [ "$p" != /usr/bin/python3 ] || continue
    if "$p" -c "import sys; sys.exit('%d.%d' % sys.version_info[:2] != '$PY_WANT')" 2>/dev/null; then
      echo "$p"
      return 0
    fi
  done
  echo "Python $PY_WANT 이 없어요. ./install.sh 를 실행하거나 brew install python@$PY_WANT 로 설치해 주세요." >&2
  return 1
}

setup_worker() {
  # 가상환경이 없거나(만들다 끊긴 것 포함) requirements.txt가 바뀌었으면 설치한다.
  local stamp="$WORKER_VENV/.installed" py
  if [ ! -x "$WORKER_VENV/bin/python" ] || [ ! -x "$WORKER_VENV/bin/pip" ]; then
    py=$(find_python) || return 1
    "$py" -m venv "$WORKER_VENV"
  fi
  if [ ! -f "$stamp" ] || [ worker/requirements.txt -nt "$stamp" ]; then
    echo "워커 패키지 설치..."
    # bin/pip, bin/uvicorn 안에는 만들 때의 폴더 위치가 적혀 있다. python -m으로 부르면 폴더를 옮겨도 된다
    "$WORKER_VENV/bin/python" -m pip install -q --upgrade pip
    "$WORKER_VENV/bin/python" -m pip install -q -r worker/requirements.txt
    touch "$stamp"
  fi
  # 실시간 번역 녹음의 Apple 받아쓰기(macOS 26 이상)와 초벌 번역(macOS 26.4 이상) 도우미. 없거나 빌드에 실패하면 다른 것을 쓴다
  build_helper "Apple 받아쓰기" worker/apple_stt/stream.swift apple_stt_stream "실시간 번역은 Whisper로 받아써요"
  build_helper "Apple 번역" worker/apple_mt/translate.swift apple_mt "초벌 번역은 NLLB로 해요"
}

# build_helper <이름> <소스> <실행 파일 이름> <실패하면 어떻게 되나>: 소스가 바뀌었을 때만 빌드한다 (swiftc 필요)
build_helper() {
  local src="$2" bin="$WORKER_DIR/bin/$3"
  [ "$(uname)" = "Darwin" ] || return 0
  if [ ! -x "$bin" ] || [ "$src" -nt "$bin" ]; then
    # /usr/bin/swiftc는 개발 도구가 없어도 있다 (부르면 설치 창만 뜬다)
    if ! xcode-select -p >/dev/null 2>&1 || ! command -v swiftc >/dev/null 2>&1; then
      echo "$1 도우미를 만들지 못했어요: 개발 도구(Command Line Tools)가 없어요. $4"
      echo "  xcode-select --install 로 설치한 뒤 다시 켜면 만들어요."
      return 0
    fi
    echo "$1 도우미 빌드..."
    mkdir -p "$WORKER_DIR/bin"
    swiftc -parse-as-library -O "$src" -o "$bin" 2>>"$WORKER_LOG" \
      || echo "  빌드 실패: $4 ($WORKER_LOG 참고)"
  fi
}

start_worker() {
  if worker_running; then
    echo "워커 이미 실행 중 (pid $(cat "$WORKER_PID_FILE"))"
    return 0
  fi
  setup_worker
  warn_nice
  mkdir -p "$WORKER_DIR"
  # .env의 워커용 값(WORKER_*, HF_TOKEN)만 넘긴다. 모델 캐시는 Hugging Face 기본 위치
  # (~/.cache/huggingface)를 쓴다. 다른 곳에 두려면 .env에 WORKER_HF_HOME을 지정한다.
  (
    set -a
    [ -f .env ] && eval "$(grep -E '^(WORKER_[A-Z_]*|HF_TOKEN)=' .env || true)"
    set +a
    if [ -n "${WORKER_HF_HOME:-}" ]; then export HF_HOME="$WORKER_HF_HOME"; fi
    nohup "$WORKER_VENV/bin/python" -m uvicorn worker.app:app --host 127.0.0.1 --port "$WORKER_PORT" \
      >> "$WORKER_LOG" 2>&1 &
    echo $! > "$WORKER_PID_FILE"
  )
  echo -n "워커 모델 로딩 대기"
  for i in $(seq 1 600); do
    if curl -s "http://127.0.0.1:${WORKER_PORT}/health" 2>/dev/null | grep -q '"ok":true'; then
      echo " -> 준비 완료 (http://127.0.0.1:${WORKER_PORT})"
      return 0
    fi
    if ! worker_running; then
      echo " -> 실패. 로그 확인: $WORKER_LOG" >&2
      tail -20 "$WORKER_LOG" >&2
      return 1
    fi
    echo -n "."
    sleep 1
  done
  echo " -> 시간 초과. 로그 확인: $WORKER_LOG" >&2
  return 1
}

# 프로세스를 끄고 정말 꺼질 때까지 기다린다 (열린 연결 때문에 버티면 강제로). 안 기다리면 새 워커가 포트를 못 잡는다
end_process() {
  kill "$1" 2>/dev/null || return 0
  for i in $(seq 1 40); do
    kill -0 "$1" 2>/dev/null || return 0
    sleep 0.25
  done
  kill -9 "$1" 2>/dev/null || true
}

stop_worker() {
  if worker_running; then
    end_process "$(cat "$WORKER_PID_FILE")"
  fi
  rm -f "$WORKER_PID_FILE"
}

manager_running() {
  is_running "$MANAGER_PID_FILE" "manager.py"
}

start_manager() {
  if manager_running; then
    return 0
  fi
  local py="$WORKER_VENV/bin/python"
  [ -x "$py" ] || py=$(find_python) || return 0
  warn_nice
  mkdir -p "$WORKER_DIR"
  MANAGER_PORT="$MANAGER_PORT" WORKER_PORT="$WORKER_PORT" nohup "$py" "$(pwd)/manager.py" >> "$MANAGER_LOG" 2>&1 &
  echo $! > "$MANAGER_PID_FILE"
  sleep 1
  if manager_running; then
    echo "관리 프로그램 시작: 설정 화면에서 켜고 끌 수 있어요"
  else
    echo "관리 프로그램을 켜지 못했어요. 로그 확인: $MANAGER_LOG" >&2
  fi
}

stop_manager() {
  if manager_running; then
    end_process "$(cat "$MANAGER_PID_FILE")"
  fi
  rm -f "$MANAGER_PID_FILE"
}

docker_ok() {
  docker info >/dev/null 2>&1
}

# Docker가 꺼져 있으면 켜고 기다린다 (최대 5분. OrbStack은 처음 켤 때 화면에서 몇 번 눌러 줘야 할 수 있다)
start_docker() {
  local apps="${VN_APPS:-/Applications}" app="" i
  docker_ok && return 0
  if [ -d "$apps/OrbStack.app" ]; then app=OrbStack
  elif [ -d "$apps/Docker.app" ]; then app=Docker
  else
    echo "Docker가 꺼져 있거나 없어요. 쓰던 Docker를 켜거나, 없으면 ./install.sh 를 실행해 주세요." >&2
    return 1
  fi
  echo "$app 을(를) 켜는 중... 창이 뜨면 안내대로 눌러 주세요 (OrbStack은 Docker를 고르면 돼요)"
  open -a "$app" || true
  for i in $(seq 1 "${VN_DOCKER_WAIT:-150}"); do
    docker_ok && return 0
    sleep 2
  done
  echo "$app 이(가) 아직 준비되지 않았어요. 창에서 처음 설정을 마친 뒤 다시 실행해 주세요." >&2
  return 1
}

# 요약과 번역에 쓰는 Ollama 앱이 꺼져 있으면 뒤에서 켠다 (모델을 올리지는 않는다)
open_ollama() {
  [ -d "${VN_APPS:-/Applications}/Ollama.app" ] || return 0
  curl -s -m 3 -o /dev/null http://127.0.0.1:11434/api/version || open -gj -a Ollama || true
}

# 메뉴 막대 앱(menubar/)을 이 맥에서 빌드해 넣고 연다. 이 맥에서 만든 앱이라 "확인되지 않은 개발자" 경고가 없다
make_app() {
  local dir="${VN_APP_DIR:-$HOME/Applications}" app bin tmp pid i
  app="$dir/Voice Notes.app"; bin="$app/Contents/MacOS/VoiceNotes"
  if [ -x "$bin" ] && [ -z "$(find menubar public/icon.svg -type f -newer "$bin")" ] \
    && [ "$(plutil -extract VNRoot raw "$app/Contents/Info.plist" 2>/dev/null)" = "$(pwd)" ]; then
    echo "메뉴 막대 앱이 이미 있어요: $app"
  else
    if ! xcode-select -p >/dev/null 2>&1; then
      echo "앱을 만들려면 개발 도구가 필요해요. xcode-select --install 로 설치한 뒤 다시 실행해 주세요." >&2
      return 1
    fi
    echo "메뉴 막대 앱을 만드는 중..."
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/vn_app.XXXXXX")
    mkdir -p "$tmp/a.app/Contents/MacOS" "$tmp/a.app/Contents/Resources" "$dir"
    if ! swiftc -O -swift-version 5 -target arm64-apple-macos14.0 menubar/*.swift -o "$tmp/a.app/Contents/MacOS/VoiceNotes" 2>"$tmp/log"; then
      cat "$tmp/log" >&2; rm -rf "$tmp"
      echo "앱을 만들지 못했어요. 그동안은 ./vn.sh start --local 로 켤 수 있어요." >&2
      return 1
    fi
    cp menubar/Info.plist "$tmp/a.app/Contents/Info.plist"
    plutil -replace VNRoot -string "$(pwd)" "$tmp/a.app/Contents/Info.plist"
    # 아이콘은 없어도 앱은 된다
    "$tmp/a.app/Contents/MacOS/VoiceNotes" --icon public/icon.svg "$tmp/i.iconset" 2>/dev/null && iconutil -c icns "$tmp/i.iconset" -o "$tmp/a.app/Contents/Resources/AppIcon.icns" || true
    codesign --force --sign - "$tmp/a.app" 2>/dev/null || { rm -rf "$tmp"; echo "앱에 서명하지 못했어요." >&2; return 1; }
    # 열려 있는 옛 앱만 끝낸다 (서버는 그대로)
    for pid in $(pgrep -f "^$bin" || true); do
      kill "$pid" 2>/dev/null || true
      for i in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    done
    rm -rf "$app"
    mv "$tmp/a.app" "$app"
    rm -rf "$tmp"
    echo "메뉴 막대 앱을 넣었어요: $app"
  fi
  [ "${1:-}" = "--no-open" ] || open "$app"
}

# 이미지를 새로 만들지 못해도(인터넷 끊김 등) 앞서 만든 이미지가 있으면 그것으로 켠다
compose_up() {
  docker compose up -d --build && return 0
  echo "이미지를 새로 만들지 못해 앞서 만든 것으로 켜 볼게요." >&2
  docker compose up -d --no-build
}

# 지금 끄면 끊기는 일이 있으면 무엇인지 출력한다 (없거나 웹 서버가 꺼져 있으면 아무것도 출력하지 않는다)
busy_with() {
  local now
  now=$(curl -s -m 5 "http://127.0.0.1:${PORT}/api/recordings" 2>/dev/null \
    | grep -oE '"status": *"(recording|finishing|queued|transcribing|converting|summarizing)"' || true)
  case "$now" in
    *recording*|*finishing*) echo "녹음하거나 마무리하는 중" ;;
    *summarizing*) echo "요약하거나 번역하는 중" ;;
    ?*) echo "글을 만드는 중" ;;
  esac
}

usage() {
  cat <<'USAGE'
사용법: ./vn.sh <command>

  start     워커 준비(설치) -> 관리 프로그램 -> 이미지 빌드 -> 컨테이너 기동 -> cloudflared 터널 + 터널 감시 시작 (전체 스택)
            워커는 미리 켜지 않는다: 녹음하거나 글을 만들 때 저절로 켜지고, 다 쓰면 바로 꺼진다
            --local 을 붙이면 터널 없이 로컬(http://localhost:포트)에서만 띄운다
            Docker가 꺼져 있으면 켜고 기다린다. 메뉴 막대 앱의 [켜기]는 --local로 켠다
  stop      터널 감시·터널 종료 + 컨테이너 정지 + 워커 종료 (데이터 볼륨은 유지)
  restart   설정(.env) 변경 반영 후 재기동 (컨테이너 재생성) + 터널 확인·감시
  rebuild   소스 변경 반영 후 재빌드 + 재기동 + 터널 확인·감시
            restart/rebuild 모두 --local 을 붙이면 터널은 건드리지 않는다. 터널이 살아 있으면 주소를 유지한다
  status    워커 + 컨테이너 + 접속 주소(로컬·터널) + 터널 감시 상태
  logs      voice-notes 로그 팔로우
  health    워커/웹 /health 확인 (로컬)
  worker    워커만 관리: worker start|stop|restart|logs|setup (setup은 켜지 않고 패키지·도우미만 준비)
  app       메뉴 막대 앱(Voice Notes)을 만들어 ~/Applications에 넣고 연다 (--no-open이면 열지 않음)
  docker    Docker가 꺼져 있으면 켜고 기다린다
  busy      지금 끄면 끊기는 일(녹음·글 만들기·요약)이 있으면 출력
  manager   관리 프로그램(설정 화면의 켜기·끄기)만 관리: manager start|stop|restart. start·restart·rebuild가 함께 켠다
  tunnel    터널만 관리: tunnel start|stop|restart|status|logs (그냥 tunnel 은 start)
            start   죽어 있으면 새로 띄우고 감시를 켠다 (살아 있으면 주소 유지)
            restart 주소를 새로 받는다 (주소가 바뀐다)
            감시는 30초마다 주소를 확인해 두 번 연속 응답이 없으면 새로 띄우고 macOS 알림을 띄운다
            (웹 서버가 꺼져 있는 동안에는 건드리지 않음, 기록: /tmp/vn_cf_watch.log)
  url       현재 터널 HTTPS 주소만 출력

  예전 이름 up/down 도 start/stop 과 같게 동작한다.
USAGE
}

# 비밀번호를 정하기 전에는 밖으로 열지 않는다
may_tunnel() {
  grep -q '"hash"' "$AUTH_FILE" 2>/dev/null && return 0
  echo "터널을 켜지 않았어요: 아직 비밀번호가 없어요." >&2
  echo "  이 노트북에서 http://localhost:${PORT} 를 열고 [설정] → [휴대폰]에서 비밀번호를 정한 뒤 다시 실행해 주세요." >&2
  return 1
}

# 지금 터널 주소를 앱과 설정 화면이 읽을 파일에 맞춘다. at: 받은 때, open: 실제로 열리는 것을 한 번이라도 확인했나
save_url() {
  local url
  url=$(tunnel_running && tunnel_url || true)
  if [ -z "$url" ]; then
    rm -f "$TUNNEL_FILE"
  elif ! grep -qF "\"$url\", \"at\"" "$TUNNEL_FILE" 2>/dev/null; then
    write_url "$url" false
  fi
}

write_url() {
  printf '{"url": "%s", "at": %s, "open": %s}\n' "$1" "$(( $(date +%s) - $(tunnel_age) ))" "$2" > "$TUNNEL_FILE.tmp" && mv "$TUNNEL_FILE.tmp" "$TUNNEL_FILE"
}

seen_open() {
  grep -qF "\"$(tunnel_url)\"" "$TUNNEL_FILE" 2>/dev/null && grep -q '"open": true' "$TUNNEL_FILE"
}

# 터널과 감시를 켠다 (비밀번호가 있을 때만)
open_tunnel() {
  may_tunnel || return 0
  ensure_tunnel >/dev/null || true
  save_url
  start_watch >/dev/null
}

# 명령이 똑같은 프로그램을 끝낸다. pid 파일이 없어져 놓친 것이 남아 외부 주소를 열어 두지 않게
end_leftover() {
  local pid cmd
  ps -axww -o pid=,command= | while read -r pid cmd; do
    [ "$cmd" != "$1" ] || kill "$pid" 2>/dev/null || true
  done
}

start_tunnel() {
  may_tunnel || return 1
  end_leftover "cloudflared tunnel --url http://127.0.0.1:${PORT}"
  rm -f "$TUNNEL_LOG"
  nohup cloudflared tunnel --url "http://127.0.0.1:${PORT}" > "$TUNNEL_LOG" 2>&1 &
  echo $! > "$TUNNEL_PID_FILE"
  local url
  url=$(wait_for_url)
  if [ -z "$url" ]; then
    stop_tunnel
    if grep -q 'status 429' "$TUNNEL_LOG" 2>/dev/null; then
      echo "터널을 못 띄웠어요: Cloudflare가 임시 터널 만들기를 잠시 막았어요(429, 짧은 시간에 여러 번 만든 경우)." >&2
      echo "  감시가 켜져 있으면 1분 뒤부터 간격을 늘려 가며 다시 시도해요. 보통 10분쯤 지나면 풀려요." >&2
    else
      echo "터널 URL을 못 받았어요. 로그 확인: $TUNNEL_LOG" >&2
    fi
    return 1
  fi
  save_url
  echo "--- 접속 URL (PC/폰 공용, HTTPS) ---"
  echo "$url"
}

tunnel_running() {
  [ -f "$TUNNEL_PID_FILE" ] && kill -0 "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null
}

# 터널을 켠 지 몇 초인지. macOS의 ps에는 etimes가 없어 etime([[일-]시:]분:초)을 센다
tunnel_age() {
  ps -o etime= -p "$(cat "$TUNNEL_PID_FILE" 2>/dev/null || echo 0)" 2>/dev/null \
    | awk -F'[-:]' '{ n = split("1 60 3600 86400", m, " "); for (i = 0; i < NF; i++) s += $(NF - i) * m[i + 1] } END { print s + 0 }'
}

# 주소로 실제 접속이 되는지 본다 (되면 적어 둔다). 프로세스가 살아 있어도, 네트워크가 끊겼다 돌아오면 임시 터널이
# Cloudflare 쪽에서 지워져 주소가 죽는다(로그: "Tunnel not found").
# 새 주소를 너무 일찍 보통 방법으로 찾으면 "없는 주소"라는 답이 이 맥이나 공유기에 남아 더 오래 안 열린다.
# 그래서 답을 기억해 두지 않는 Cloudflare 원래 이름 서버에 바로 묻고, 거기 나온 IP로 연결해 본다
tunnel_open() {
  local url host ns out ip="" answered="" code
  tunnel_running || return 1
  url=$(tunnel_url)
  [ -n "$url" ] || return 1
  host="${url#https://}"
  for ns in $(dig +time=2 +tries=1 +short NS trycloudflare.com 2>/dev/null | grep -E '^[a-z0-9.-]+$' | head -2 || true); do
    out=$(dig +time=2 +tries=1 +short A "$host" "@$ns" 2>/dev/null) || continue
    answered=1
    ip=$(echo "$out" | grep -E '^[0-9.]+$' | head -1 || true)
    break
  done
  if [ -n "$ip" ]; then
    code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' --resolve "$host:443:$ip" "$url/health" || true)
  elif [ -n "$answered" ] || [ "$(tunnel_age)" -lt 90 ]; then
    return 1
  else  # 이름 서버에 바로 물을 수 없는 네트워크: 넉넉히 지난 뒤에만 보통 방법으로
    code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "$url/health" || true)
  fi
  case "$code" in ''|000|530) return 1 ;; esac  # 530: 주소는 있는데 이어진 터널이 없다
  seen_open || write_url "$url" true
}

# 새 주소가 아직 퍼지는 중인가. 한 번이라도 열렸으면 아니다. $1: 기다릴 시간(초)
tunnel_new() {
  tunnel_running && ! seen_open && [ "$(tunnel_age)" -lt "${1:-$GRACE_SEC}" ]
}

# 휴대폰(외부 주소)으로 녹음 중이거나, 끊긴 그 녹음을 서버가 기다리고 있나. 이 맥에서만 되는 요청으로 묻는다.
# 휴대폰인지 알 수 없거나 물어보지 못했으면 그렇다고 본다
phone_recording() {
  local py="$WORKER_VENV/bin/python"
  [ -x "$py" ] || py=$(find_python 2>/dev/null) || return 1
  "$py" - "http://127.0.0.1:${PORT}/api" <<'PY'
import json, sys, urllib.request
get = lambda path: json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(sys.argv[1] + path, timeout=5))
try:
    now = [get("/stream/" + r["id"]) for r in get("/recordings") if r.get("status") == "recording"]
except (OSError, ValueError, KeyError, TypeError):
    sys.exit(0)
sys.exit(0 if any(s.get("alive") and s.get("remote") is not False for s in now) else 1)
PY
}

# 터널이 떠 있으면 그대로 두고(주소 유지), 꺼져 있으면 새로 띄운다.
ensure_tunnel() {
  if tunnel_running && ! tunnel_open && ! tunnel_new && ! phone_recording; then
    echo "터널 주소가 죽어 있어요(네트워크가 끊겼다 돌아온 경우). 새로 띄웁니다. 주소가 바뀌어요."
    stop_tunnel
  fi
  if tunnel_running; then
    echo "--- 접속 URL (PC/폰 공용, HTTPS, 기존 터널 유지) ---"
    grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' "$TUNNEL_LOG" 2>/dev/null | head -1
  else
    echo "cloudflared 터널 시작..."
    start_tunnel
  fi
}

# restart/rebuild 뒤 접속 주소를 보여 준다. --local이면 터널은 건드리지 않는다.
after_restart() {
  if [ "${1:-}" != "--local" ]; then
    open_tunnel
  fi
  show_access
}

stop_tunnel() {
  if [ -f "$TUNNEL_PID_FILE" ]; then
    kill "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null || true
    rm -f "$TUNNEL_PID_FILE"
  fi
  end_leftover "cloudflared tunnel --url http://127.0.0.1:${PORT}"
  rm -f "$TUNNEL_FILE"
}

tunnel_url() {
  grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' "$TUNNEL_LOG" 2>/dev/null | head -1 || true
}

# 접속 주소와 터널·감시 상태를 한눈에 보여 준다 (status, start/restart 뒤, tunnel status).
show_access() {
  local url since last
  save_url
  echo "--- 접속 주소 ---"
  if curl -s -m 3 -o /dev/null "http://127.0.0.1:${PORT}/health"; then
    echo "로컬:  http://localhost:${PORT}"
  else
    echo "로컬:  http://localhost:${PORT} (웹 서버 응답 없음)"
  fi
  if tunnel_running; then
    url=$(tunnel_url)
    since=$(ps -o etime= -p "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null | tr -d ' ' || true)
    if tunnel_open; then
      echo "터널:  ${url:-주소 확인 중} (응답 OK, 휴대폰에서는 비밀번호로 로그인, pid $(cat "$TUNNEL_PID_FILE"), 켜진 지 ${since:-?})"
    elif tunnel_new; then
      echo "터널:  ${url:-주소 받는 중} (방금 띄움: 주소가 퍼지는 데 1~2분 걸릴 수 있어요, pid $(cat "$TUNNEL_PID_FILE"))"
    else
      echo "터널:  ${url:-주소 없음} (응답 없음, pid $(cat "$TUNNEL_PID_FILE"), 켜진 지 ${since:-?})"
      echo "       감시가 켜져 있으면 곧 새로 띄워요. 바로 하려면 ./vn.sh tunnel restart"
    fi
  elif watch_running; then
    if grep -q 'status 429' "$TUNNEL_LOG" 2>/dev/null; then
      echo "터널:  아직 못 띄움 (Cloudflare가 잠시 막음, 429). 감시가 간격을 늘려 가며 다시 시도 중"
    else
      echo "터널:  아직 못 띄움. 감시가 다시 시도 중 (로그: $TUNNEL_LOG)"
    fi
  else
    echo "터널:  꺼짐 (켜려면 ./vn.sh tunnel start)"
  fi
  if watch_running; then
    last=$(tail -1 "$WATCH_LOG" 2>/dev/null || true)
    echo "감시:  실행 중 (pid $(cat "$WATCH_PID_FILE"), 마지막 기록: ${last:-없음})"
  else
    echo "감시:  꺼짐"
  fi
}

watch_running() {
  [ -f "$WATCH_PID_FILE" ] && kill -0 "$(cat "$WATCH_PID_FILE")" 2>/dev/null
}

start_watch() {
  if watch_running; then
    return 0
  fi
  end_leftover "bash $SELF _watch"
  nohup "$SELF" _watch >> "$WATCH_LOG" 2>&1 &
  echo $! > "$WATCH_PID_FILE"
  echo "터널 감시 시작: 주소가 죽으면 새로 띄워요 (기록: $WATCH_LOG)"
}

stop_watch() {
  if watch_running; then
    kill "$(cat "$WATCH_PID_FILE")" 2>/dev/null || true
  fi
  end_leftover "bash $SELF _watch"
  rm -f "$WATCH_PID_FILE"
}

notify() {
  [ "$(uname)" = "Darwin" ] || return 0
  is_running data/menubar.pid VoiceNotes && return 0  # 메뉴 막대 앱이 알린다
  osascript -e "display notification \"$1\" with title \"voice-notes\"" >/dev/null 2>&1 || true
}

# 터널 감시 루프 (start_watch가 백그라운드로 띄운다).
# - 웹 서버가 꺼져 있으면(down, 재빌드 중) 터널을 건드리지 않는다.
# - 새 주소는 처음 열릴 때까지 GRACE_SEC 동안 기다린다 (새로 띄워도 안 열리면 최대 10분까지 늘린다).
# - 잠깐의 네트워크 흔들림에 주소가 바뀌지 않게, 두 번 연속 응답이 없을 때만 새로 띄운다.
# - 휴대폰으로 녹음 중이거나 끊긴 그 녹음을 서버가 기다리는 동안에는 바꾸지 않는다.
# - 새로 띄우기에 실패하면(인터넷 끊김, Cloudflare 429 등) 60초부터 최대 10분까지 늘려 가며 다시 한다.
watch_loop() {
  local fails=0 wait=1 backoff=60 grace=$GRACE_SEC short url tell="" held=""
  short=$(( WATCH_SEC / 3 > 0 ? WATCH_SEC / 3 : 1 ))
  echo "$(date '+%F %T') 감시 시작 (pid $$)"
  while true; do
    sleep "$wait"
    # macOS는 /tmp에서 3일 동안 안 건드린 파일을 지운다. 없어지면 켜져 있는 터널을 꺼진 것으로 안다
    touch -c "$TUNNEL_PID_FILE" "$WATCH_PID_FILE" "$TUNNEL_LOG" "$WATCH_LOG"
    if ! curl -s -m 5 -o /dev/null "http://127.0.0.1:${PORT}/health"; then
      fails=0; wait=$WATCH_SEC
      continue
    fi
    if tunnel_open; then
      [ -z "$tell" ] || notify "터널 주소가 바뀌었어요: $tell"
      fails=0; wait=$WATCH_SEC; backoff=60; grace=$GRACE_SEC; tell=""; held=""
      continue
    fi
    if tunnel_new "$grace"; then
      wait=$(( short < 5 ? short : 5 ))
      continue
    fi
    fails=$((fails + 1))
    wait=$short
    [ "$fails" -ge 2 ] || continue
    if phone_recording; then
      [ -n "$held" ] || echo "$(date '+%F %T') 주소가 응답하지 않지만 휴대폰 녹음이 끝날 때까지 바꾸지 않음"
      held=1
      continue
    fi
    echo "$(date '+%F %T') 터널 주소 응답 없음 -> 새로 띄움"
    held=""
    seen_open || grace=$(( grace * 2 > 600 ? 600 : grace * 2 ))
    stop_tunnel
    url=$(start_tunnel 2>&1 | grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' | head -1 || true)
    if [ -n "$url" ]; then
      echo "$(date '+%F %T') 새 주소: $url"
      tell=$url; fails=0; backoff=60; wait=$short
    else
      echo "$(date '+%F %T') 새로 띄우기 실패, ${backoff}초 뒤 다시 (로그: $TUNNEL_LOG)"
      wait=$backoff
      backoff=$((backoff * 2 > 600 ? 600 : backoff * 2))
    fi
  done
}

case "${1:-}" in
  start|up)
    start_docker
    open_ollama
    echo "[1/3] 추론 워커 준비, 관리 프로그램 기동..."
    prepare_worker
    start_manager
    echo "[2/3] 컨테이너 기동..."
    compose_up
    if [ "${2:-}" = "--local" ]; then
      echo "[3/3] 터널 생략 (--local)"
    else
      echo "[3/3] cloudflared 터널 확인..."
      open_tunnel
    fi
    show_access
    ;;
  stop|down)
    echo "[1/3] 터널 감시·터널 종료..."
    stop_watch
    stop_tunnel
    echo "[2/3] 컨테이너 정지..."
    if docker_ok; then docker compose down; else echo "Docker가 이미 꺼져 있어요"; fi
    echo "[3/3] 워커와 관리 프로그램 종료..."
    stop_worker
    stop_manager
    ;;
  restart)
    start_docker
    prepare_worker
    start_manager
    docker compose up -d --force-recreate voice-notes
    after_restart "${2:-}"
    ;;
  rebuild)
    start_docker
    prepare_worker
    start_manager
    docker compose build voice-notes
    docker compose up -d --force-recreate voice-notes
    after_restart "${2:-}"
    ;;
  status)
    echo "--- 워커 ---"
    if worker_running; then
      echo "실행 중 (pid $(cat "$WORKER_PID_FILE"), $(curl -s "http://127.0.0.1:${WORKER_PORT}/health" || echo '응답 없음'))"
    else
      echo "꺼짐 (쉬는 중이면 정상이에요: 필요할 때 저절로 켜져요)"
    fi
    echo "--- 관리 프로그램 ---"
    if manager_running; then
      echo "실행 중 (pid $(cat "$MANAGER_PID_FILE"), 설정 화면의 켜기·끄기)"
    else
      echo "꺼짐 (켜려면 ./vn.sh manager start)"
    fi
    echo "--- 컨테이너 ---"
    docker compose ps
    show_access
    ;;
  logs) docker compose logs -f -t voice-notes ;;
  health)
    echo -n "워커: "; curl --silent --show-error "http://127.0.0.1:${WORKER_PORT}/health" || true; echo
    echo -n "웹:   "; curl --silent --show-error "http://127.0.0.1:${PORT}/health" || true; echo
    ;;
  worker)
    case "${2:-}" in
      start) start_worker ;;
      stop) stop_worker; echo "워커 종료" ;;
      restart) stop_worker; sleep 1; start_worker ;;
      logs) tail -f "$WORKER_LOG" ;;
      setup) mkdir -p "$WORKER_DIR"; setup_worker ;;
      *) echo "사용법: ./vn.sh worker start|stop|restart|logs|setup"; exit 1 ;;
    esac
    ;;
  manager)
    case "${2:-}" in
      start) start_manager ;;
      stop) stop_manager; echo "관리 프로그램 종료" ;;
      restart) stop_manager; start_manager ;;
      *) echo "사용법: ./vn.sh manager start|stop|restart"; exit 1 ;;
    esac
    ;;
  tunnel)
    case "${2:-start}" in
      start) open_tunnel; show_access ;;
      stop) stop_watch; stop_tunnel; echo "터널 감시와 터널을 껐어요 (웹·워커는 그대로)" ;;
      restart)
        may_tunnel || exit 1
        stop_tunnel
        echo "터널을 새로 띄워요 (주소가 바뀌어요)..."
        start_tunnel >/dev/null || true
        start_watch >/dev/null
        show_access
        ;;
      status) show_access ;;
      logs) tail -f "$WATCH_LOG" ;;
      *) echo "사용법: ./vn.sh tunnel start|stop|restart|status|logs"; exit 1 ;;
    esac
    ;;
  app) make_app "${2:-}" ;;
  docker) start_docker ;;
  busy) busy_with ;;
  _watch) watch_loop ;;
  url) tunnel_url ;;
  *) usage; exit 1 ;;
esac
