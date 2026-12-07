"""명령 하나를 돌리는 동안 노트북 전체의 GPU 사용률과 프로세스별 CPU 사용량을 잰다.
Apple 음성 인식처럼 계산이 다른 시스템 프로세스에서 도는 경우를 보려고 만들었다 (sudo 없이).
- GPU: ioreg의 IOAccelerator "Device Utilization %"를 0.5초마다 읽는다
- CPU: 시작·끝의 `ps -A` 누적 CPU 시간 차이 ÷ 걸린 시간 (1.0 = 코어 하나 꽉 참)
사용법: python sys_usage.py --out 사용량.json -- <명령...>
"""
import json
import re
import subprocess
import sys
import threading
import time


def cpu_times() -> dict:
    out = subprocess.run(["ps", "-A", "-o", "pid=,time=,comm="], capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, t, comm = parts
        sec = 0.0
        for x in t.split(":"):  # [[h:]m:]s.ss
            sec = sec * 60 + float(x)
        res[pid] = (comm.rsplit("/", 1)[-1], sec)
    return res


def gpu_util() -> int | None:
    out = subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True).stdout
    m = re.search(r'"Device Utilization %"=(\d+)', out)
    return int(m.group(1)) if m else None


argv = sys.argv[1:]
out = None
if "--out" in argv:
    i = argv.index("--out"); out = argv[i + 1]; del argv[i:i + 2]
cmd = argv[argv.index("--") + 1:]

gpu, stop = [], threading.Event()


def sampler():
    while not stop.is_set():
        g = gpu_util()
        if g is not None:
            gpu.append(g)
        stop.wait(0.5)


c0, t0 = cpu_times(), time.time()
th = threading.Thread(target=sampler, daemon=True)
th.start()
rc = subprocess.run(cmd).returncode
stop.set(); th.join()
c1, el = cpu_times(), time.time() - t0

per = {}
for pid, (comm, s) in c1.items():
    d = s - c0.get(pid, (comm, 0.0))[1]
    if d > 0:
        per[comm] = per.get(comm, 0.0) + d
top = sorted(per.items(), key=lambda x: -x[1])[:12]
res = {"걸린_초": round(el, 1), "GPU_평균": round(sum(gpu) / len(gpu), 1) if gpu else None,
       "GPU_p90": sorted(gpu)[int(len(gpu) * 0.9)] if gpu else None,
       "CPU_전체_코어": round(sum(per.values()) / el, 2),
       "CPU_상위": [(c, round(s / el, 3)) for c, s in top]}
print(json.dumps(res, ensure_ascii=False))
if out:
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
sys.exit(rc)
