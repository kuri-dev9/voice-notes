"""Windows용 코드의 가짜 시험 (몇 초). 모델을 부르지 않고, 맥에서도 돈다: python windows/tests/check.py

화면 글 바꾸기, .env 읽기, faster-whisper 엔진의 결과 꼴·중지·CPU로 넘어가기(가짜 모델), 켜기와 끄기(임시 폴더, 다른 포트).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
import numpy as np  # noqa: E402


def pages() -> None:
    from server.words import windows
    from windows import pages as p
    assert windows("이 맥이에요. 이 맥은, 이 맥을, 이 맥에. 이 Mac 안. 문맥이 맥락. 노트북이 노트북으로") == \
        "이 PC예요. 이 PC는, 이 PC를, 이 PC에. 이 PC 안. 문맥이 맥락. PC가 PC로"
    for name in p.CHANGES:
        text, missing = p.convert(name, (ROOT / "public" / name).read_text(encoding="utf-8"))
        assert not missing, f"{name}에 없는 글: {missing}"
        shown = "\n".join(x for x in text.splitlines() if not x.strip().startswith("//"))
        assert "vn.sh" not in shown and not re.search(r"이 맥|노트북", shown), name


def settings_file() -> None:
    from windows import common as c
    d = c.compose_defaults()
    assert d["OLLAMA_MODEL"] == "gemma4:12b" and d["STREAM_MODE"] == "rolling" and d["PUBLISH_URL"] == "" and len(d) >= 20, d
    old = c.ROOT
    with tempfile.TemporaryDirectory() as t:
        c.ROOT = Path(t)
        (c.ROOT / ".env").write_text("\ufeffA=1 # 설명\nB='a#b $c'\n#C=3\nD=\nWORKER_X=y\nPUBLISH_URL=http://host.docker.internal:99/x#y\n", encoding="utf-8")
        assert c.dotenv() == {"A": "1", "B": "a#b $c", "WORKER_X": "y", "PUBLISH_URL": "http://127.0.0.1:99/x#y"}, c.dotenv()
    c.ROOT = old


def engine() -> None:
    """가짜 faster_whisper로 결과 꼴을 본다. 진짜 모듈은 부르지 않는다"""
    word = types.SimpleNamespace(start=0.1, end=0.4, word=" 안녕", probability=0.9)

    class Fake:
        broken = ()
        made = []

        def __init__(self, path, device, compute_type, **kw):
            self.kind = (Path(path).name, device, compute_type)
            Fake.made.append(self.kind)
            if device in Fake.broken:
                raise RuntimeError("Library cublas64_12.dll is not found")
            assert kw["local_files_only"]

        def encode(self, features):
            return features

        def transcribe(self, audio, **kw):
            assert audio.dtype == np.float32 and kw["vad_filter"] is False

            def go():
                for i in range(max(1, len(audio) // 480000)):
                    self.encode(audio)
                    yield types.SimpleNamespace(start=i * 30.0, end=i * 30.0 + 2, text=" 안녕", avg_logprob=-0.2, compression_ratio=1.1, no_speech_prob=0.01,
                                                temperature=0.0, words=[word] if kw["word_timestamps"] else None)
            return go(), types.SimpleNamespace(language=kw["language"] or "ko")

        def detect_language(self, audio):
            return "ko", 0.8, [("ko", 0.8), ("en", 0.2)]
    sys.modules["faster_whisper"] = types.SimpleNamespace(WhisperModel=Fake)
    from worker import cancel
    from worker import engine_faster as e
    with tempfile.TemporaryDirectory() as t:
        e.MODELS, e.CONF, e.TRYING = Path(t) / "whisper", Path(t) / "engine.json", Path(t) / "gpu.trying"
        for m in ("large-v3-turbo", "small"):
            (e.MODELS / m).mkdir(parents=True)
            for f in ("model.bin", "config.json", "tokenizer.json"):
                (e.MODELS / m / f).touch()
        e._keep(model="large-v3-turbo", device="cuda")
        e.load()
        assert e.info() == {"model": "faster-whisper-large-v3-turbo", "whisper_device": "cuda", "why": None} and not e.TRYING.exists()
        Fake.broken = ("cuda",)
        e.load()
        assert e.info()["model"] == "faster-whisper-small" and e.info()["whisper_device"] == "cpu" and e.info()["why"], e.info()
        # 켜다가 통째로 죽은 것이 두 번이면 GPU를 더 시험하지 않는다
        e.TRYING.write_text("2", encoding="utf-8")
        Fake.made.clear()
        e.load()
        assert Fake.made == [("small", "cpu", "int8")] and e._conf()["device"] == "cpu", Fake.made
        assert e.plan({"model": "small"}, {"WORKER_WHISPER_MODEL": "mlx-community/whisper-large-v3-turbo"}, False)[0] == ("small", "cpu", "int8")
    r = e.transcribe(np.zeros(960000, dtype=np.float32), language="ko", word_timestamps=True, hallucination_silence_threshold=2.0)
    assert r["text"] == " 안녕 안녕" and set(r["segments"][0]) >= {"start", "end", "text", "avg_logprob", "compression_ratio", "no_speech_prob", "words"}
    assert r["segments"][0]["words"] == [{"start": 0.1, "end": 0.4, "word": " 안녕", "probability": 0.9}]
    assert "words" not in e.transcribe(np.zeros(16000), language=None)["segments"][0]
    assert e.transcribe(np.zeros(0, dtype=np.float32))["segments"] == [] and e.lang_probs(np.zeros(16000))["en"] == 0.2
    cancel.stop("j")
    try:
        cancel.run("j", e.transcribe, np.zeros(960000, dtype=np.float32))
        raise AssertionError("멈추지 않음")
    except cancel.Cancelled:
        pass


def on_off() -> None:
    """한글과 빈칸이 든 임시 폴더에서 관리 프로그램과 웹 서버만 켰다가 끈다 (워커와 외부 주소는 켜지 않는다)"""
    with tempfile.TemporaryDirectory(prefix="음성 노트 ") as t:
        root = Path(t) / "voice notes"
        for d in ("server", "windows", "public", "worker"):
            shutil.copytree(ROOT / d, root / d, ignore=shutil.ignore_patterns("__pycache__", ".venv"))
        for f in ("manager.py", "docker-compose.yml"):
            shutil.copyfile(ROOT / f, root / f)
        (root / ".env").write_text("VOICE_NOTES_PORT=18095\nWORKER_PORT=18096\nMANAGER_PORT=18094\n", encoding="utf-8")
        (root / "data").mkdir()
        (root / "data/win.json").write_text('{"llm": false}', encoding="utf-8")
        (root / "data/worker").mkdir()
        (root / "data/worker/engine.json").write_text('{"model": "small", "device": "cpu", "why": null}', encoding="utf-8")

        def vn(*a):
            return subprocess.run([sys.executable, str(root / "windows/vn.py"), *a], capture_output=True, text=True, encoding="utf-8", timeout=100, cwd=t)

        def get(path, **head):
            req = urllib.request.Request("http://127.0.0.1:18095" + path, headers=head)
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, ""
        try:
            r = vn("start")
            assert r.returncode == 0 and "아직 비밀번호가 없어요" in r.stdout, r.stdout + r.stderr
            assert not (root / "data/tunnel.json").exists() and not (root / "data/run/tunnel.pid").exists()
            health = json.loads(get("/health")[1])
            assert health["ok"] and health["worker"]["usable"], health
            stt = json.loads(get("/api/stt/status?notes=1")[1])
            assert (stt["engine"], stt["setting"], stt["reason"]) == ("whisper", "whisper", "small, CPU"), stt
            assert "이 PC 안에서만" in get("/settings.js")[1]
            code, page = get("/api/recordings", Host="x.trycloudflare.com")
            assert code == 401 or code == 403, f"밖에서 온 요청이 막히지 않음: {code}"
            before = json.loads((root / "data/run/server.pid").read_text())["pid"]
            assert vn("start", "--local").returncode == 0 and json.loads((root / "data/run/server.pid").read_text())["pid"] == before, "켜져 있는데 또 켬"
        finally:
            t0 = time.monotonic()
            r = vn("stop")
        assert r.returncode == 0, r.stderr
        assert not list((root / "data/run").glob("*.pid")), "끄지 못한 것이 있음"
        assert "Finished server process" in (root / "data/run/server.log").read_text(encoding="utf-8"), "스스로 끝내지 못하고 강제로 끝냄"
        print(f"  끄는 데 {time.monotonic() - t0:.1f}초")
        try:
            get("/health")
            raise AssertionError("껐는데 답함")
        except OSError:
            pass


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    for f in (pages, settings_file, engine, on_off):
        f()
        print("통과:", f.__name__)
