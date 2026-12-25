"""녹음 중 녹음 ↔ 번역 전환을 가짜 받아쓰기 워커로 몇 초 만에 확인한다: 소리와 낱말이 빠지거나 겹치지 않는지, 번역이 켜지고 꺼지는지,
빠르게 여러 번 눌러도 마지막 상태가 되는지, 끝난 뒤 처리. 실제 모델·워커·네트워크·data 폴더를 쓰지 않는다.
사용법: python bench/scripts/mode_switch_check.py [apple | edge | whisper]  (비우면 모두)
"""
import asyncio
import contextlib
import io
import json
import os
import random
import re
import sys
import tempfile
import wave
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="vn-check-")
os.environ["WORKER_URL"] = os.environ["OLLAMA_URL"] = "http://127.0.0.1:9"  # 닿지 않는 곳
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fastapi.staticfiles as sf
import httpx
import numpy as np

_Real = sf.StaticFiles
sf.StaticFiles = lambda directory, html=False: _Real(directory=directory, html=html, check_dir=False)
from server import app as A  # noqa: E402
from server import live_tr, settings, stream  # noqa: E402

SR = 16000
STEP = 200                     # 낱말 번호 n은 크기 (n+1)*STEP인 소리로 적어 둔다
LOG = {"open": [], "ollama": 0, "tr": 0}


def sound(langs_at, sec, gap=0.12):
    """(소리, [(시작, 끝, 번호, 언어)]). 0.3~0.5초짜리 낱말이 쉼 gap을 두고 이어진다"""
    x, words, t, n, rnd = np.ones(int(sec * SR), dtype="<i2"), [], 0.2, 0, random.Random(5)
    while t + 0.6 < sec:
        d = rnd.choice([0.3, 0.4, 0.5])
        x[int(t * SR):int((t + d) * SR)] = (n + 1) * STEP
        words.append((t, t + d, n, langs_at(t)))
        t, n = t + d + gap + (0.9 if n % 9 == 8 else 0), n + 1
    return x, words


LANG = {}


def hear(x, langs):
    """소리에서 낱말을 읽는다 (조각만 들려도 낸다: 겹치거나 잘리면 드러나게)"""
    out, i = [], 0
    edge = np.flatnonzero(np.diff(x)) + 1
    for a, b in zip([0, *edge.tolist()], [*edge.tolist(), len(x)]):
        if b > a and x[a] >= STEP / 2 and b - a > 0.05 * SR:
            n = round(int(x[a]) / STEP) - 1
            if LANG[n] in langs:
                w = f"가{n}" if LANG[n] == "ko" else f"en{n}"
                out.append({"lang": LANG[n], "words": [{"word": " " + w, "start": a / SR, "end": b / SR, "conf": 0.9}], "b": b})
    return out


def pcm(body):
    with wave.open(io.BytesIO(body[body.index(b"RIFF"):])) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2")


class Worker(httpx.AsyncBaseTransport):
    """워커 흉내: 받은 소리에서 끝난 낱말만 확정하고, 닫으면 모두 확정한다"""
    def __init__(self):
        self.s = {}

    async def handle_async_request(self, req):
        p, body = req.url.path, await req.aread()
        out = {}
        if p == "/live/open":
            langs = dict(httpx.QueryParams(body.decode()))["langs"].split(",")
            assert "x" not in self.s or self.s["x"]["closed"], "앞 세션을 닫지 않고 새로 열었다"
            self.s["x"] = {"langs": langs, "x": np.zeros(0, "<i2"), "sent": 0, "closed": False}
            LOG["open"].append(langs)
            await asyncio.sleep(0.002)
        elif p.startswith("/live/"):
            s = self.s["x"]
            assert not s["closed"]
            if req.method == "POST":
                s["x"] = np.concatenate([s["x"], np.frombuffer(body, "<i2")])
            else:
                s["closed"] = True
                await asyncio.sleep(0.002)
            got = [w for w in hear(s["x"], s["langs"]) if s["closed"] or w["b"] < len(s["x"]) - 0.3 * SR]
            new, s["sent"] = got[s["sent"]:], len(got)
            out = {"segments": new, "partial": "", "error": None, "lang": new[-1]["lang"] if new else s["langs"][0]}
        elif p in ("/transcribe", "/lang"):
            x = pcm(body)
            hits = hear(x, ["ko", "en"])
            field = lambda k: (re.findall(rf'name="{k}"\r\n\r\n([^\r]*)'.encode(), body) or [b""])[0].decode()
            names = [h["lang"] for h in hits]
            lang = field("language") if p == "/transcribe" else "auto"
            if lang not in ("ko", "en"):
                can = field("languages").split(",")
                lang = max(can, key=names.count)
            segs = [{"text": h["words"][0]["word"], "words": h["words"]} for h in hits if h["lang"] == lang]
            out = {"language": lang, "segments": segs}
        elif p == "/vad":
            x = pcm(body)
            on = np.flatnonzero(np.abs(x) >= STEP / 2)
            out = {"spans": [[float(on[0]) / SR, float(on[-1]) / SR]] if len(on) else []}
        elif p == "/embed":
            out = {"embedding": [1.0, 0.0, 0.0]}
        elif p == "/cluster":
            out = {"labels": [0] * len(json.loads(body)["embeddings"])}
        elif p == "/mt":
            out = {"text": "초벌"}
        return httpx.Response(200, json=out)


class Translator:
    name, model = "fake", "fake"

    def __init__(self): pass
    async def warmup(self): pass
    async def aclose(self): pass
    def remember(self, *a): pass

    async def translate(self, text, lang, found, on_text=None):
        LOG["tr"] += 1
        await asyncio.sleep(0.001)
        return "번역 " + text, {"sec": 0.0}


live_tr.LiveTranslator = Translator
A.power.ensure = lambda *a, **k: None
A.power.use = lambda *a, **k: contextlib.nullcontext()
A.power.ollama = lambda: contextlib.nullcontext()
A.power.ollama_begin = lambda: LOG.update(ollama=LOG["ollama"] + 1)
A.power.ollama_end = lambda: LOG.update(ollama=LOG["ollama"] - 1)
A.stt_status = lambda pair, notes=False: {"engine": "apple", "reason": None}
A.settings.engines = lambda order=None: []


class WS:
    def __init__(self): self.sent = []
    async def send_json(self, m): self.sent.append(m)


async def run(name, start, plan, sec=30, lang_at=None, record_only=False, ready_at=0.0, stop_at=None, engine="apple"):
    """plan: [(초, 화면, 언어)]. 끝난 세션과 넣은 낱말을 돌려준다"""
    LOG.update(open=[], tr=0)
    x, words = sound(lang_at or (lambda t: "ko"), sec)
    LANG.clear(); LANG.update({n: lg for _, _, n, lg in words})
    pair, notes = (start, None) if start and len(start) > 1 else (None, None if record_only else ["ko"])
    pcm = A.RECORDINGS_DIR / f"{name}.pcm"
    s = stream.StreamSession(name, pcm, "http://w", translate=pair or notes, engine=engine, notes=bool(notes), record_only=record_only)
    s.http, s.ws, s.wake_task, s.ollama_on = httpx.AsyncClient(transport=Worker(), base_url="http://w"), WS(), None, bool(pair)
    LOG["ollama"] = int(s.ollama_on)
    A.SESSIONS[name] = s
    A.upsert_meta({"id": name, "created_at": A.utc_now(), "status": "recording", **({"mode": "translate", "langs": pair} if pair else {})})
    if not ready_at and not record_only:
        s.start_listening()
    plan, i = list(plan), 0
    for k in range(0, int((stop_at or sec) * 10)):
        t = k / 10
        while plan and plan[0][0] <= t:
            _, view, langs = plan.pop(0)
            i += 1
            m = await A.change_mode(s, {"mode": view, "langs": langs, "seq": i})
            assert m["mode"] == view and m["seq"] == i and "error" not in m, m
            if s.wake_task:
                await s.wake_task
        if ready_at and t >= ready_at and not s.ready:
            s.start_listening()
        s.feed(x[k * SR // 10:(k + 1) * SR // 10].tobytes())
        if k % 3 == 2:
            await s.tick()
            if s.ollama_on and not s.translating():
                s.ollama_on = False
                A.power.ollama_end()
            await asyncio.sleep(0.002)
    await A.finalize_stream(s)
    await asyncio.sleep(0.05)
    with wave.open(str(A.RECORDINGS_DIR / f"{name}.wav")) as w:
        assert w.readframes(w.getnframes()) == x[:int((stop_at or sec) * 10) * SR // 10].tobytes(), "저장한 소리가 달라졌다"
    assert LOG["ollama"] == 0, "번역 모델 켜고 끄기의 짝이 안 맞는다"
    return s, words, json.loads((A.TRANSCRIPTS_DIR / f"{name}.json").read_text()), A.get_meta(name)


def heard(s):
    return [int(w["word"].strip().lstrip("가en")) for u in s.utts for w in u["ws"] if u["text"]]


PART = sys.argv[1] if len(sys.argv) > 1 else ""


async def apple():
    # 1. 녹음 → 번역 → 녹음 → 번역, 쉼이 짧은 말 가운데서: 낱말이 하나도 빠지거나 겹치지 않는다
    for seed in range(12):
        rnd = random.Random(seed)
        ts = sorted(rnd.uniform(1, 40) for _ in range(5))
        plan = [(t, *(("translate", "ko,en") if i % 2 == 0 else ("notes", "ko"))) for i, t in enumerate(ts)]
        s, words, res, meta = await run(f"many{seed}", None, plan, sec=45)
        got = heard(s)
        assert got == [w[2] for w in words], (seed, [w[2] for w in words if w[2] not in got], got)
        for u in s.utts:   # 시각도 녹음 처음부터 센 것이어야 한다
            for w in u["ws"]:
                a = words[int(w["word"].strip().lstrip("가en"))][0]
                assert abs(w["start"] - a) < 0.35, (seed, w, a)
        assert res["lines"] and meta.get("mode") is None

    # 2. 영어 회의가 가운데 있을 때: 번역 화면 동안만 영어를 받아쓰고 번역하며, 돌아온 뒤에도 번역이 남는다
    en = lambda t: "en" if 12 <= t < 28 else "ko"
    s, words, res, meta = await run("mid", None, [(11, "translate", "ko,en"), (30, "notes", "ko")], sec=45, lang_at=en)
    assert heard(s) == [w[2] for w in words]
    assert LOG["open"] == [["ko"], ["ko", "en"], ["ko"]], LOG["open"]
    assert LOG["tr"] and any(ln.get("tr", "").startswith("번역 ") for ln in res["lines"]) and all("tr" not in ln for ln in res["lines"] if ln["lang"] == "ko")
    assert meta["stt_langs"] == ["ko", "ja", "en"] and meta["status"] == "done" and [m[1] for m in meta["modes"]] == ["notes", "translate", "notes"]
    assert res["words"] and (A.TRANSLATIONS_DIR / "mid.json").exists()

    # 3. 번역으로 시작해 녹음으로: 회의로 처리하고 번역은 남긴다. 번역만 쓰면 전과 같다
    s, words, res, meta = await run("trfirst", ["ko", "en"], [(20, "notes", "ko")], sec=30, lang_at=lambda t: "en" if t < 10 else "ko")
    assert heard(s) == [w[2] for w in words] and meta.get("mode") is None and any(ln.get("tr") for ln in res["lines"]) and res["words"]
    s, words, res, meta = await run("tronly", ["ko", "en"], [], sec=20)
    assert meta["mode"] == "translate" and "words" not in res and meta["status"] == "done"



async def edge():
    # 4. 빠르게 여러 번: 마지막 것만 남고, 제자리로 돌아오면 받아쓰기를 갈아타지 않는다
    s, words, res, meta = await run("fast", None, [(5, "translate", "ko,en"), (5.1, "notes", "ko"), (5.2, "translate", "ko,ja"), (5.3, "notes", "ko")], sec=15)
    assert LOG["open"] == [["ko"]] and heard(s) == [w[2] for w in words] and len(s.modes) == 1
    s, words, res, meta = await run("fast2", None, [(5 + i / 10, *(("translate", "ko,en") if i % 2 == 0 else ("notes", "ko"))) for i in range(7)], sec=15)
    assert LOG["open"] == [["ko"], ["ko", "en"]] and heard(s) == [w[2] for w in words] and s.view == "translate"

    # 5. 워커가 켜지기 전에 바꿈: 누른 때를 기억했다가 그 앞은 앞 언어로
    s, words, res, meta = await run("early", None, [(4, "translate", "ko,en")], sec=20, ready_at=8, lang_at=lambda t: "en" if t > 6 else "ko")
    assert heard(s) == [w[2] for w in words] and LOG["open"] == [["ko"], ["ko", "en"]], (heard(s), LOG["open"], [(round(w[0], 1), *w[2:]) for w in words])

    s, words, res, meta = await run("late", None, [(20, "translate", "ko,en")], sec=40, ready_at=25, lang_at=lambda t: "en" if t > 22 else "ko")
    assert heard(s) == [w[2] for w in words] and LOG["open"] == [["ko"], ["ko", "en"]], heard(s)

    # 6. 누르고 바로 종료해도 소리와 글이 남고, 녹음 화면으로 바꿨으면 회의로 처리한다
    s, words, res, meta = await run("stopnow", ["ko", "en"], [(9.6, "notes", "ko")], sec=20, stop_at=10)
    assert meta.get("mode") is None and heard(s)[:12] == list(range(12))

    # 7. 녹음 중 글을 꺼 둔 녹음에서 번역으로: 그때부터 받아쓰고, 앞부분은 글이 없다고 알린다
    s, words, res, meta = await run("rec", None, [(12, "translate", "ko,en")], sec=30, record_only=True)
    want = [w[2] for w in words if w[0] > 12.5]
    assert heard(s)[-len(want):] == want and meta["text_check"] == {"head": 12} and not meta.get("record_only"), (heard(s), want, meta)


async def whisper():
    # Whisper로 받아쓰는 녹음, 그리고 새 언어의 Apple 언어팩이 없어 Whisper로 넘어가는 녹음
    A.stt_status = lambda pair, notes=False: {"engine": "whisper", "reason": "언어팩이 없어요"}
    for engine in ("whisper", "apple"):
        s, words, res, meta = await run("w" + engine, None, [(10, "translate", "ko,en"), (24, "notes", "ko")], sec=36, engine=engine)
        assert heard(s) == [w[2] for w in words] and s.engine == "whisper" and s.view == "notes", (engine, heard(s))


async def main():
    for part in (apple, edge, whisper):
        if PART in ("", part.__name__):
            await part()
            print(part.__name__, "통과")


asyncio.run(main())
