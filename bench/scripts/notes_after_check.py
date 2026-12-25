"""녹음이 끝난 뒤 처리(목소리 맞추기 → 글 상태 확인 → 요약, 다시 만들기 → 요약)를 가짜 모델로 몇 초 만에 확인한다.
실제 모델·워커·네트워크·data 폴더를 쓰지 않는다. 사용법: python bench/scripts/notes_after_check.py
"""
import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="vn-check-")
os.environ["WORKER_URL"] = os.environ["OLLAMA_URL"] = "http://127.0.0.1:9"  # 닿지 않는 곳
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fastapi.staticfiles as sf
import numpy as np
from fastapi import BackgroundTasks

_Real = sf.StaticFiles
sf.StaticFiles = lambda directory, html=False: _Real(directory=directory, html=html, check_dir=False)
from server import app as A  # noqa: E402
from server import settings, speakers, voices  # noqa: E402

A.power.use = lambda *a, **k: contextlib.nullcontext()
A.power.ollama = lambda: contextlib.nullcontext()
A.check_language = lambda rec_id, path, at: A.patch_meta(rec_id, lang_check=None)
A.update_glossary = lambda *a: None
ENG = settings.Engine("ollama", "fake", "http://127.0.0.1:9")
A.settings.engines = lambda order=None: [settings.Engine("ollama", "fake", "http://127.0.0.1:9")]
used = []   # 요약에 들어간 글


def fake_summary(rec_id, text, what="both", tz=-540, job=None):
    used.append(text)
    slots = A.read_summaries(rec_id)
    for k in ("detail", "brief"):
        slots[k] = A.new_slot(slots[k], {"title": "", "lead": f"요약 {len(used)}", "short": "", "sections": [], "info": {}, "sig": A.summary_sig(rec_id)})
    A.write_summaries(rec_id, slots)


A.write_summary = fake_summary


def text_of(speaker_secs, per_sec, word="가나다라"):
    """[(화자, 초)] → 결과. per_sec: 말 1초의 글자 수"""
    words, lines, t = [], [], 0.0
    for spk, sec in speaker_secs:
        a, n = t, max(1, round(sec * per_sec / len(word)))
        for i in range(n):
            words.append({"start": round(a + i * sec / n, 3), "end": round(a + (i + 0.9) * sec / n, 3), "word": " " + word})
        t = a + sec
        lines.append({"speaker": spk, "start": a, "end": round(t, 3), "text": " ".join([word] * n)})
        t += 0.3
    return {"text": " ".join(x["text"] for x in lines), "lines": lines, "words": words, "speakers": len({s for s, _ in speaker_secs}), "duration": t}


def put(rid, result, **meta):
    (A.RECORDINGS_DIR / f"{rid}.wav").write_bytes(b"")
    (A.TRANSCRIPTS_DIR / f"{rid}.json").write_text(json.dumps(result, ensure_ascii=False))
    (A.TRANSCRIPTS_DIR / f"{rid}.txt").write_text(A.format_transcript(result))
    A.upsert_meta({"id": rid, "created_at": A.utc_now(), "status": "summarizing", **meta})
    A.speech_spans = lambda r, res: [[x["start"], x["end"]] for x in result["lines"]]


def redo(rid, new, **kw):
    A.call_worker = lambda *a, **k: json.loads(json.dumps(new))
    bg = BackgroundTasks()
    A.reprocess_recording(rid, bg, **{"langs": "", "by": "", "over": False, "tz": -540, **kw})
    for t in bg.tasks:
        t.func(*t.args, **t.kwargs)
    return A.get_recording(rid)


GOOD, BAD, NEW = text_of([(1, 20), (2, 15)], 4.5), text_of([(1, 20), (2, 15)], 1.6, "가"), text_of([(1, 20), (2, 15)], 4.5, "새로만든")

# 멀쩡한 글은 요약까지, 나쁜 글은 요약하지 않고 알린다
put("good", GOOD); A.after_notes("good", False); d = A.get_recording("good")
assert d["status"] == "done" and d["summaries"] and not d.get("text_check") and len(used) == 1
put("bad", BAD); A.after_notes("bad", False); d = A.get_recording("bad")
assert d["status"] == "done" and d["text_check"] and not d["summaries"] and len(used) == 1, d

# 정확하게 다시 만들기 → 새 글로 요약. 멈춰 두었던 표시는 없어지고, 이전 결과로 되돌리면 함께 돌아온다
d = redo("bad", NEW, by="ollama")
assert d["status"] == "done" and not d.get("text_check") and "새로만든" in used[-1] and len(used) == 2 and not d["summary_stale"]
d = A.restore_recording("bad"); assert d["text_check"] and not d["summaries"]

# 그대로 요약
bg = BackgroundTasks(); A.remake_summary("bad", bg, by="ollama"); bg.tasks[0].func(*bg.tasks[0].args)
d = A.get_recording("bad"); assert d["summaries"] and not d.get("text_check") and len(used) == 3

# 직접 고친 요약: 골랐을 때만 바꾸고 하나 보관한다. 순위가 다르면 시작하지 않는다
slots = A.read_summaries("good"); slots["brief"]["edited"] = True; A.write_summaries("good", slots)
d = redo("good", NEW, by="ollama"); assert len(used) == 3 and d["summaries"]["brief"]["edited"] and d["summary_stale"] and d["status"] == "done"
d = redo("good", NEW, by="ollama", over=True); assert len(used) == 4 and not d["summaries"]["brief"]["edited"] and d["summaries"]["brief"]["kept"]["edited"]
try:
    redo("good", NEW, by="claude,ollama"); raise SystemExit("순위가 다른데 시작했다")
except A.HTTPException as e:
    assert e.status_code == 409
d = redo("good", NEW); assert len(used) == 4 and d["status"] == "done"

# 요약까지 이어지는 동안 [중지]를 누르면 요약의 일이 멈춘다
seen = {}
A.check_language = lambda rec_id, path, at: (A.stop_recording_job(rec_id), seen.update(stop=A.JOBS[rec_id].stop.is_set(), st=A.get_meta(rec_id)["status"]))
A.summary.stop = lambda eng: None
redo("good", NEW, by="ollama", over=True); assert seen == {"stop": True, "st": "summarizing"} and not A.JOBS

# 등록한 사람과 모르는 사람: 자동 맞추기와 다시 만들기에서 원래 화자가 남는다
rng = np.random.default_rng(1)
P = np.linalg.qr(rng.normal(size=(32, 32)))[0]
who = {1: 0, 2: 5, 3: 6, 4: 1}   # 화자 → 목소리. 0, 1은 등록한 사람
FOUR = text_of([(1, 8), (2, 6), (3, 5), (4, 6), (2, 4)], 4.5)


def fake_spans(path, spans, *a, **k):
    ln = lambda t: next(x["speaker"] for x in FOUR["lines"] if x["start"] <= t <= x["end"] + 0.3)
    return np.array(spans), np.stack([voices.unit(P[who[ln(s)]] + rng.normal(size=32) * 0.05) for s, _ in spans])


A.embed_spans = fake_spans
A.VOICES.ready = lambda *a: {"가": P[0], "나": P[1]}
names = lambda d: [d["speaker_names"][str(x["speaker"])] for x in d["lines"]]
want = ["가", "모르는 목소리 1", "모르는 목소리 2", "나", "모르는 목소리 1"]
A.check_language = lambda rec_id, path, at: None
put("four", FOUR); A.after_notes("four", True); d = A.get_recording("four"); assert names(d) == want, names(d)
d = redo("four", FOUR); assert names(d) == want, names(d)
assert speakers.is_unknown("모르는 목소리 12") and not speakers.is_unknown("모르는 사람")
print("모두 통과")
