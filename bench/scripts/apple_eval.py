"""Apple SpeechAnalyzer 측정: apple_stt_stream 도우미(Swift)의 stdin에 wav를 실제 시간에 맞춰 100ms씩 흘려 넣고,
나오는 결과 줄을 타임라인으로 바꿔 stt_metrics로 잰다.
도우미 빌드: swiftc -parse-as-library -O bench/scripts/apple_stt/stream.swift -o <빌드 폴더>/apple_stt_stream
사용법: python apple_eval.py <apple_stt_stream 경로> <wav> <정답 json> <locale> [--out 결과.json] [--speed 1.0]
                               [--helper-args "--finalize-silence 0.5"]
        python apple_eval.py --from <앞서 낸 결과.json> <정답 json> [--only ko-KR] [--out 결과.json]
            (돌리지 않고 저장된 원본으로 다시 채점. --only면 한·영 동시 실행 원본에서 한 언어만 골라 단독처럼 채점)

locale에 "ko-KR+en-US"처럼 둘을 주면 도우미 두 개를 동시에 돌려 같은 소리를 넣고 단어 조각 단위로 고른다:
- 0.1초 칸마다 두 쪽 확정 조각의 신뢰도를 비교해 높은 언어로 표를 매기고, 앞뒤 1초 다수결로 다듬는다
- 같은 언어가 이어지는 구간마다 그 언어 도우미의 조각을 쓴다
- 고른 쪽의 확정 결과가 나올 때마다 그 구간 조각을 확정한다. 다른 쪽 확정 결과가 그 범위를 덮을 때까지(최대 1초) 기다린다
- 언어 판정은 앞뒤 1초 다수결이라 실제보다 조금 낙관적일 수 있다
  (임시 결과에는 조각별 시간·신뢰도가 없어서, 고르는 데는 확정 결과만 쓴다. 도우미의 --finalize-silence로 자주 확정시킨다)
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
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

BIN = 0.1      # 언어 표를 매기는 칸 (초)
SMOOTH = 10    # 앞뒤 이만큼 칸의 다수결로 다듬는다 (1초)
SILENCE = 3    # 말 없는 칸이 이보다 많이 이어지면 구간을 끊는다
WAIT_OTHER = 1.0  # 구간을 닫은 뒤 다른 쪽 결과를 기다리는 최대 시간 (초)

argv = sys.argv[1:]
out, speed, src, extra, only = None, 1.0, None, [], None
if "--out" in argv:
    i = argv.index("--out"); out = argv[i + 1]; del argv[i:i + 2]
if "--speed" in argv:
    i = argv.index("--speed"); speed = float(argv[i + 1]); del argv[i:i + 2]
if "--helper-args" in argv:  # 도우미에 그대로 넘길 인자 (예: "--finalize-silence 0.5")
    i = argv.index("--helper-args"); extra = argv[i + 1].split(); del argv[i:i + 2]
if "--only" in argv:  # --from으로 다시 채점할 때 한 언어만 (예: ko-KR)
    i = argv.index("--only"); only = argv[i + 1]; del argv[i:i + 2]
if "--from" in argv:
    i = argv.index("--from"); src = argv[i + 1]; del argv[i:i + 2]


def run_live(binary, wav, locales):
    w = wave.open(wav)
    assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, "16kHz 모노 16bit wav만 받는다"
    pcm = w.readframes(w.getnframes())
    dur = w.getnframes() / 16000
    ru0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    procs = [subprocess.Popen([binary, loc, *extra], stdin=subprocess.PIPE, stdout=subprocess.PIPE) for loc in locales]
    lines = {loc: [] for loc in locales}
    clock = {"t0": None}

    def reader(proc, out_list):
        for raw in proc.stdout:
            s = raw.decode("utf-8", "replace").strip()
            if s.startswith("{"):
                r = json.loads(s)
                # 시각은 이 쪽 시계(첫 조각을 넣은 때부터)로 다시 잰다
                r["t"] = (time.perf_counter() - clock["t0"]) * speed if clock["t0"] else 0.0
                out_list.append(r)

    ths = [threading.Thread(target=reader, args=(p, lines[loc]), daemon=True) for p, loc in zip(procs, locales)]
    for th in ths:
        th.start()
    CH = 3200  # 100ms
    clock["t0"] = t0 = time.perf_counter()
    for n, i in enumerate(range(0, len(pcm), CH), 1):
        for p in procs:
            p.stdin.write(pcm[i:i + CH]); p.stdin.flush()
        wait = n * 0.1 / speed - (time.perf_counter() - t0)
        if wait > 0:
            time.sleep(wait)
    for p in procs:
        p.stdin.close()
    for p, th in zip(procs, ths):
        p.wait(); th.join()
    ru1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    for loc in locales:
        if lines[loc] and "error" in lines[loc][0]:
            print(lines[loc][0]); sys.exit(1)
    cpu = round((ru1.ru_utime + ru1.ru_stime - ru0.ru_utime - ru0.ru_stime) / (dur / speed), 2)
    return lines, dur, cpu


def single_timeline(ls):
    """확정 결과는 이어 붙이고, 아직 확정 안 된(volatile) 결과는 화면에만 보탠다"""
    finals, tl, volatile = "", [], ""
    for r in ls:
        if "text" not in r:
            continue
        if r["final"]:
            finals += r["text"]
            volatile = ""
        else:
            volatile = r["text"]
        tl.append((round(r["t"], 3), finals, finals + volatile))
    return finals, tl


def has_text(s):
    return any(c.isalnum() for c in s)


def merged_timeline(by_loc, dur):
    """0.1초 칸마다 신뢰도가 높은 언어로 표를 매기고(앞뒤 1초 다수결로 다듬음), 같은 언어가 이어지는 구간마다 그 언어 글을 쓴다"""
    locs = list(by_loc)
    # 확정 조각: (언어, 글, 시작, 끝, 신뢰도, 나온 시각)
    words = {loc: [(loc, w[0], w[1], w[2], w[3], r["t"]) for r in by_loc[loc] if r.get("final")
                   for w in r.get("words", []) if has_text(w[0])] for loc in locs}
    nb = int(dur / BIN) + 2
    conf = {loc: [None] * nb for loc in locs}
    for loc in locs:
        for w in words[loc]:
            for k in range(int(w[2] / BIN), min(nb, int(w[3] / BIN) + 1)):
                conf[loc][k] = max(w[4], 0)
    raw = []
    for k in range(nb):
        cs = [(conf[loc][k], loc) for loc in locs if conf[loc][k] is not None]
        raw.append(max(cs)[1] if cs else None)
    lab = []
    for k in range(nb):
        if raw[k] is None:
            lab.append(None); continue
        win = [x for x in raw[max(0, k - SMOOTH):k + SMOOTH + 1] if x]
        lab.append(max(set(win), key=win.count))
    # 구간: 같은 언어가 이어지는 칸 (말 없는 칸이 SILENCE개 넘게 이어지면 끊는다)
    runs, cur, gap = [], None, 0
    for k, l in enumerate(lab):
        if l is None:
            gap += 1
            if cur and gap > SILENCE:
                runs.append(cur); cur = None
            continue
        if cur and (l != cur["loc"]):
            runs.append(cur); cur = None
        if cur is None:
            cur = {"loc": l, "a": k, "b": k}
        cur["b"] = k; gap = 0
    if cur:
        runs.append(cur)
    # 확정 조각 묶음: 고른 언어 쪽의 확정 결과 하나에서 이 구간에 드는 조각들. 그 결과가 나온 시각에 확정한다.
    # 다만 다른 쪽의 확정 결과가 이 범위를 덮을 때까지(최대 WAIT_OTHER초) 기다린다 (언어 판정에 다른 쪽 신뢰도를 쓰므로)
    regions = []
    for ru in runs:
        lo, hi, loc = ru["a"] * BIN, (ru["b"] + 1) * BIN, ru["loc"]
        ws = [w for w in words[loc] if lo <= (w[2] + w[3]) / 2 < hi]
        for te in sorted({w[5] for w in ws}):
            piece = sorted([w for w in ws if w[5] == te], key=lambda w: w[2])
            end = piece[-1][3]
            t = te
            for other in locs:
                if other == loc:
                    continue
                cover = [w[5] for w in words[other] if w[3] >= end - 0.05]
                t = max(t, min(min(cover) if cover else te, te + WAIT_OTHER))
            regions.append({"start": piece[0][2], "end": end, "loc": loc, "t": t, "text": "".join(w[1] for w in piece),
                            "conf": {l: (lambda c: round(sum(c) / len(c), 3) if c else None)(
                                [x for x in conf[l][ru["a"]:ru["b"] + 1] if x is not None]) for l in locs}})
    regions.sort(key=lambda g: g["start"])
    # 화면: 확정된 구간 + 지금 언어 쪽의 임시 글
    events = sorted([dict(r, loc_=loc) for loc in locs for r in by_loc[loc] if "text" in r], key=lambda r: r["t"])
    tl, vol = [], {loc: (0, "") for loc in locs}
    for r in events:
        vol[r["loc_"]] = (0, "") if r["final"] else (r.get("conf", 0), r["text"])
        t = r["t"]
        fin = " ".join(g["text"].strip() for g in regions if g["t"] <= t)
        # 임시 글(조각별 시간·신뢰도가 없다)은 마지막으로 확정된 구간의 언어 쪽 것을 보여 준다
        done = [g for g in regions if g["t"] <= t]
        cur = done[-1]["loc"] if done else locs[0]
        v = vol[cur][1] or next((x[1] for x in vol.values() if x[1]), "")
        tl.append((round(t, 3), fin, (fin + " " + v).strip()))
    return " ".join(g["text"].strip() for g in regions), tl, regions


if src:
    ref = argv[0]
    prev = json.load(open(src, encoding="utf-8"))
    lines, wav = prev["results"][0]["raw"], prev["wav"]
    if only:
        lines = {only: lines[only]}
    locales, cpu = list(lines), prev["results"][0].get("CPU_비율")
    w = wave.open(wav); dur = w.getnframes() / w.getframerate()
else:
    binary, wav, ref, locale = argv[:4]
    locales = locale.split("+")
    lines, dur, cpu = run_live(binary, wav, locales)
turns = json.load(open(ref, encoding="utf-8"))

if len(locales) == 1:
    final, timeline = single_timeline(lines[locales[0]])
    groups = None
else:
    final, timeline, groups = merged_timeline(lines, dur)
m = evaluate(timeline, turns, final_text=final)
m.update({"엔진": "apple-" + "+".join(locales), "끝난뒤_밀림_초": round(timeline[-1][0] - dur, 2) if timeline else None,
          "CPU_비율": cpu})
print(json.dumps({k: v for k, v in m.items() if k != "차례별"}, ensure_ascii=False))
if out:
    json.dump({"wav": wav, "results": [{**m, "final": final, "timeline": timeline, "groups": groups,
                                        "raw": lines}]}, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
