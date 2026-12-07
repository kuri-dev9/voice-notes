"""Apple SpeechAnalyzer 측정: apple_stt_stream 도우미(Swift)의 stdin에 wav를 실제 시간에 맞춰 100ms씩 흘려 넣고,
나오는 결과 줄을 타임라인으로 바꿔 stt_metrics로 잰다.
도우미 빌드: swiftc -parse-as-library -O bench/scripts/apple_stt/stream.swift -o <빌드 폴더>/apple_stt_stream
사용법: python apple_eval.py <apple_stt_stream 경로> <wav> <정답 json> <locale> [--out 결과.json] [--speed 1.0]
"""
import json
import os
import resource
import subprocess
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(__file__))
from stt_metrics import evaluate  # noqa: E402

argv = sys.argv[1:]
out, speed = None, 1.0
if "--out" in argv:
    i = argv.index("--out"); out = argv[i + 1]; del argv[i:i + 2]
if "--speed" in argv:
    i = argv.index("--speed"); speed = float(argv[i + 1]); del argv[i:i + 2]
binary, wav, ref, locale = argv[:4]
turns = json.load(open(ref, encoding="utf-8"))

w = wave.open(wav)
assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, "16kHz 모노 16bit wav만 받는다"
pcm = w.readframes(w.getnframes())
dur = w.getnframes() / 16000

ru0 = resource.getrusage(resource.RUSAGE_CHILDREN)
proc = subprocess.Popen([binary, locale], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=False)
lines = []
t0 = None


def reader():
    for raw in proc.stdout:
        s = raw.decode("utf-8", "replace").strip()
        if s.startswith("{"):
            r = json.loads(s)
            # 시각은 이 쪽 시계(첫 조각을 넣은 때부터)로 다시 잰다
            r["t"] = (time.perf_counter() - t0) * speed if t0 else 0.0
            lines.append(r)


th = threading.Thread(target=reader, daemon=True)
th.start()
CH = 3200  # 100ms
t0 = time.perf_counter()
for n, i in enumerate(range(0, len(pcm), CH), 1):
    proc.stdin.write(pcm[i:i + CH]); proc.stdin.flush()
    wait = n * 0.1 / speed - (time.perf_counter() - t0)
    if wait > 0:
        time.sleep(wait)
proc.stdin.close()
proc.wait(); th.join()
ru1 = resource.getrusage(resource.RUSAGE_CHILDREN)
if lines and "error" in lines[0]:
    print(lines[0]); sys.exit(1)

# 확정 결과는 이어 붙이고, 아직 확정 안 된(volatile) 결과는 화면에만 보탠다
finals, timeline, volatile = "", [], ""
for r in lines:
    if "text" not in r:
        continue
    if r["final"]:
        finals += r["text"]
        volatile = ""
    else:
        volatile = r["text"]
    timeline.append((round(r["t"], 3), finals, finals + volatile))
m = evaluate(timeline, turns, final_text=finals)
m.update({"엔진": f"apple-{locale}", "끝난뒤_밀림_초": round(timeline[-1][0] - dur, 2) if timeline else None,
          "CPU_비율": round((ru1.ru_utime + ru1.ru_stime - ru0.ru_utime - ru0.ru_stime) / (dur / speed), 2)})
print(json.dumps(m, ensure_ascii=False))
if out:
    json.dump({"wav": wav, "results": [{**m, "final": finals, "timeline": timeline}]}, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
