#!/usr/bin/env bash
# voice-notes 운영 헬퍼. 이 디렉터리에서 실행한다.
set -euo pipefail

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PORT="$(grep -E '^VOICE_NOTES_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-8095}"

TUNNEL_LOG=/tmp/vn_cf_tunnel.log
TUNNEL_PID_FILE=/tmp/vn_cf_tunnel.pid

wait_for_url() {
  for i in $(seq 1 30); do
    url=$(grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' "$TUNNEL_LOG" 2>/dev/null | head -1)
    if [ -n "$url" ]; then
      echo "$url"
      return 0
    fi
    sleep 1
  done
  echo ""
}

usage() {
  cat <<'USAGE'
사용법: ./vn.sh <command>

  up        이미지 빌드 -> 컨테이너 기동 -> cloudflared 터널 시작 (전체 스택)
  down      터널 종료 + 컨테이너 정지 (데이터 볼륨은 유지)
  restart   설정(.env) 변경 반영 후 재기동 (컨테이너 재생성)
  rebuild   소스 변경 반영 후 재빌드 + 재기동
  status    컨테이너 + 터널 상태
  logs      voice-notes 로그 팔로우
  health    /health 확인 (로컬)
  url       현재 터널 HTTPS 주소 출력
USAGE
}

start_tunnel() {
  rm -f "$TUNNEL_LOG"
  nohup cloudflared tunnel --url "http://localhost:${PORT}" > "$TUNNEL_LOG" 2>&1 &
  echo $! > "$TUNNEL_PID_FILE"
  local url
  url=$(wait_for_url)
  if [ -z "$url" ]; then
    echo "터널 URL을 못 받았어요. 로그 확인: $TUNNEL_LOG" >&2
    return 1
  fi
  echo "--- 접속 URL (PC/폰 공용, HTTPS) ---"
  echo "$url"
}

stop_tunnel() {
  if [ -f "$TUNNEL_PID_FILE" ]; then
    kill "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null || true
    rm -f "$TUNNEL_PID_FILE"
  fi
}

case "${1:-}" in
  up)
    echo "[1/2] 컨테이너 기동..."
    docker compose up -d --build
    echo "[2/2] cloudflared 터널 시작..."
    start_tunnel
    ;;
  down)
    echo "[1/2] 터널 종료..."
    stop_tunnel
    echo "[2/2] 컨테이너 정지..."
    docker compose down
    ;;
  restart)
    docker compose up -d --force-recreate voice-notes
    ;;
  rebuild)
    docker compose build voice-notes
    docker compose up -d --force-recreate voice-notes
    ;;
  status)
    echo "--- 컨테이너 상태 ---"
    docker compose ps
    echo "--- 터널 상태 ---"
    if [ -f "$TUNNEL_PID_FILE" ] && kill -0 "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null; then
      url=$(grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' "$TUNNEL_LOG" 2>/dev/null | head -1)
      echo "실행 중 (${url:-주소 확인 중})"
    else
      echo "꺼짐"
    fi
    ;;
  logs) docker compose logs -f -t voice-notes ;;
  health) curl --fail --silent --show-error "http://127.0.0.1:${PORT}/health"; echo ;;
  url)
    grep -o 'https://[a-zA-Z0-9.-]*\.trycloudflare\.com' "$TUNNEL_LOG" 2>/dev/null | head -1
    ;;
  *) usage; exit 1 ;;
esac
