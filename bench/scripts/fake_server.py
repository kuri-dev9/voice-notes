"""화면 시험이 같이 쓰는 가짜 서버: 실제 웹 서버를 빈 포트에 잠깐 띄우고 받아쓰기 워커·번역·전원 관리는 가짜로 바꾼다.
실제 모델·워커·data 폴더·네트워크를 쓰지 않는다 (start_screen_check.py, phone_ui_check.py)
"""
import contextlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


ROOT, WP, SP = Path(__file__).resolve().parents[2], port(), port()
os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="vn-start-"), WORKER_URL=f"http://127.0.0.1:{WP}", OLLAMA_URL="http://127.0.0.1:9")
sys.path.insert(0, str(ROOT))
import fastapi  # noqa: E402
import fastapi.staticfiles as sf  # noqa: E402
import uvicorn  # noqa: E402

_Real = sf.StaticFiles
sf.StaticFiles = lambda directory, html=False: _Real(directory=str(ROOT / "public"), html=html)
from server import app as A, live_tr  # noqa: E402

# ---------- 가짜 워커: 소리 1.5초마다 한 마디 ----------
worker, live = fastapi.FastAPI(), {}
SAY = {"ko": "발표 자료부터 정할까요", "en": "Could we move the demo to Friday"}


@worker.api_route("/{path:path}", methods=["GET", "POST", "DELETE"])
async def fake(path: str, req: fastapi.Request):
    body = await req.body()
    if path == "live/open":
        live.clear()
        live.update(langs=(await req.form())["langs"].split(","), sec=0.0, n=0)
        return {}
    if path.startswith("live/") and live:
        live["sec"] += len(body) / 32000 if req.method == "POST" else 0
        new = []
        while (live["n"] + 1) * 1.5 < live["sec"]:
            t, lang = live["n"] * 1.5, (know := [x for x in live["langs"] if x in SAY])[live["n"] % len(know)]
            ws = SAY[lang].split()
            new.append({"lang": lang, "words": [{"word": " " + w, "start": t + i * 0.12, "end": t + i * 0.12 + 0.1, "conf": 0.9} for i, w in enumerate(ws)]})
            live["n"] += 1
        return {"segments": new, "partial": "", "error": None, "lang": live["langs"][0]}
    if path == "cluster":
        return {"labels": [0] * len(json.loads(body)["embeddings"])}
    return {"embedding": [1.0, 0.0], "labels": [0], "spans": [], "segments": [], "language": "ko", "text": "초벌"}


class Translator:
    name = model = "fake"

    def __init__(self, *a, **k): pass
    async def warmup(self): pass
    async def aclose(self): pass
    def remember(self, *a): pass

    async def translate(self, text, lang, found, on_text=None):
        return "시연을 금요일로 옮길 수 있을까요?", {"sec": 0.0}


STT = {"setting": "auto", "engine": "apple", "reason": None, "missing": [], "installable": []}
live_tr.LiveTranslator = Translator
READY = [True]
A.power.usable = lambda now: READY[0]
A.power.ensure = lambda *a, **k: None
A.power.use = lambda *a, **k: contextlib.nullcontext()
A.power.ollama = lambda: contextlib.nullcontext()
A.power.ollama_begin = A.power.ollama_end = lambda: None
A.stt_status = lambda pair, notes=False: dict(STT)
A.settings.engines = lambda order=None: []

for app, p in ((worker, WP), (A.app, SP)):
    threading.Thread(target=uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=p, log_level="error")).run, daemon=True).start()
for p in (WP, SP):
    for _ in range(100):
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", p), 0.2):
            break
        time.sleep(0.1)
URL = f"http://localhost:{SP}"
