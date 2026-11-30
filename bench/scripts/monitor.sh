#!/usr/bin/env bash
# 0.5초마다 자원 사용량을 CSV로 기록한다. 종료는 kill.
# 열: 시각, 워커 CPU%, 워커 RSS(MB), GPU 사용률%, GPU 메모리(MB), 시스템 여유 메모리%
# 사용법: monitor.sh <워커 pid> <출력 csv>
pid="$1"; out="$2"
echo "t,worker_cpu,worker_rss_mb,gpu_util,gpu_mem_mb,mem_free_pct" > "$out"
while true; do
  read -r cpu rss < <(ps -o %cpu=,rss= -p "$pid" 2>/dev/null || echo "0 0")
  gpu=$(ioreg -r -d 1 -c IOAccelerator 2>/dev/null | grep -oE '"Device Utilization %"=[0-9]+' | head -1 | cut -d= -f2)
  gmem=$(ioreg -r -d 1 -c IOAccelerator 2>/dev/null | grep -oE '"In use system memory"=[0-9]+' | head -1 | cut -d= -f2)
  free=$(memory_pressure 2>/dev/null | awk -F': ' '/free percentage/{gsub("%","",$2);print $2}')
  echo "$(python3 -c 'import time;print(round(time.time(),2))'),${cpu},$((rss / 1024)),${gpu:-0},$(( ${gmem:-0} / 1048576 )),${free:-0}" >> "$out"
  sleep 0.5
done
