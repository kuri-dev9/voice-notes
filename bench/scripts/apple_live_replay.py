"""워커 apple_live.LiveSession(한·영 고르기)을 저장된 도우미 출력으로 다시 돌려 본다 (도우미·소리 없이, 몇 초 만에).
apple_eval.py가 저장한 원본(raw: 언어마다 결과 줄과 나온 시각 t)을 시각 순서대로 넣고, 0.25초마다 poll해서
서버가 받는 것과 같은 확정 구간을 만든다. 서버의 확정 시각을 흉내 내 stt_metrics로 잰다.
사용법: worker/.venv/bin/python apple_live_replay.py <apple_eval 결과.json> <정답 json>
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from stt_metrics import evaluate  # noqa: E402
from worker import apple_live as al  # noqa: E402

res = json.load(open(sys.argv[1], encoding="utf-8"))["results"][0]
turns = json.load(open(sys.argv[2], encoding="utf-8"))
raw = res["raw"]
clock = {"t": 0.0}
al.time.monotonic = lambda: clock["t"]  # 시계를 흉내 낸다


class FakeEngine:
    def __init__(self, lang):
        self.lang = lang
        self.lock = threading.Lock()
        self.words, self.through, self.volatile, self.vol_end, self.error = [], 0.0, "", 0.0, None

    def take(self, r):
        if r.get("final"):
            self.words += [(w[0], w[1], w[2], w[3], clock["t"]) for w in r.get("words", []) if al.has_text(w[0])]
            self.through = max(self.through, r["end"])
            self.volatile = ""
        elif "text" in r:
            self.volatile = r["text"]
            self.vol_end = r.get("end", 0.0) if r["text"].strip() else 0.0


langs = [k.split("-")[0] for k in raw]
s = al.LiveSession.__new__(al.LiveSession)
s.langs, s.lock, s.committed, s.lead, s.cur, s.touched, s.fed = langs, threading.Lock(), 0.0, [], langs[0], 0.0, 0
s.engines = {lg: FakeEngine(lg) for lg in langs}
events = sorted([(r["t"], k.split("-")[0], r) for k, rs in raw.items() for r in rs if "text" in r], key=lambda x: x[0])
end = events[-1][0] + 3
committed, timeline, i, t = "", [], 0, 0.0
while t < end:
    t += 0.25
    clock["t"] = t
    while i < len(events) and events[i][0] <= t:
        s.engines[events[i][1]].take(events[i][2]); i += 1
    out = s.poll(final=t >= end - 0.25)
    for seg in out["segments"]:
        committed = (committed + " " + seg["text"]).strip()
    timeline.append((round(t, 2), committed, (committed + " " + out["partial"]).strip()))
m = evaluate(timeline, turns, final_text=committed)
print(json.dumps({k: v for k, v in m.items() if k != "차례별"}, ensure_ascii=False))
