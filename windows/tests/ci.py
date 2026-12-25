"""설치한 Windows 폴더에서 진짜로 켜 보는 시험 (GitHub Actions에서만 쓴다: .github/workflows/windows.yml).

  python windows/tests/ci.py <단계> <설치 폴더> <합성 음성.wav>      단계: server -> stt -> speakers -> llm -> live -> stop

단계마다 따로 돌고, 켜 둔 서버는 다음 단계로 이어진다. 외부 주소는 켜지 않는다. 번역·요약은 정해진 답만 주는 가짜 Ollama로 본다.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STAGE, DIR, WAV = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
KEEP = WAV.with_suffix(".json")   # 앞 단계가 만든 녹음 번호
if os.environ.get("CI") != "true":
    sys.exit("진짜 모델을 쓰는 시험이라 GitHub Actions에서만 돌려요")
sys.path.insert(0, str(DIR))
os.chdir(DIR)
import psutil  # noqa: E402
import requests  # noqa: E402

from windows import common as c  # noqa: E402

BASE = f"http://127.0.0.1:{c.PORT}"
web = requests.Session()
web.trust_env = False


def vn(*a: str) -> str:
    r = subprocess.run([sys.executable, str(DIR / "windows/vn.py"), *a], capture_output=True, text=True, encoding="utf-8", timeout=300)
    print(f"$ vn.py {' '.join(a)}\n{r.stdout}{r.stderr}", flush=True)
    assert r.returncode == 0, f"vn.py {a} 실패"
    return r.stdout


def ok(what: str) -> None:
    print("통과:", what, flush=True)


def ours() -> list[str]:
    out = []
    for p in psutil.process_iter():
        try:
            if p.pid != os.getpid() and Path(p.exe()).is_relative_to(DIR / "tools"):
                out.append(" ".join(p.cmdline()))
        except (psutil.Error, OSError, ValueError):
            pass
    return out


def recording(rec: str, *want: str, limit: float = 300) -> dict:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        r = web.get(f"{BASE}/api/recordings/{rec}", timeout=30).json()
        if r["status"] in want:
            return r
        assert r["status"] != "error", r.get("error")
        time.sleep(0.5)
    raise AssertionError(f"{want}까지 {limit}초가 넘음: {r['status']}")


def heard(text: str, need: int) -> None:
    hits = [w for w in ("meeting", "schedule", "server", "budget", "customer", "tomorrow", "network", "report") if w in text.lower()]
    assert len(hits) >= need, f"받아쓴 글에 알아볼 낱말이 모자람: {hits}"
    print("  알아본 낱말:", ", ".join(hits))


def server() -> None:
    t0 = time.monotonic()
    vn("start")
    print(f"  켜는 데 {time.monotonic() - t0:.1f}초")
    h = web.get(BASE + "/health", timeout=10).json()
    assert h["ok"] and h["worker"]["usable"] and not h["worker"]["ok"], h
    assert not (c.TUNNEL.exists() or c.alive("tunnel") or c.alive("watch")), "비밀번호가 없는데 외부 주소를 켬"
    assert "아직 비밀번호가 없어요" in vn("tunnel", "start") and not c.alive("tunnel")
    ok("켜기. 비밀번호가 없으면 외부 주소는 켜지지 않음")

    out = {"Host": "abc.trycloudflare.com"}

    def outside(path: str) -> int:
        return web.get(BASE + path, headers=out, allow_redirects=False, timeout=10).status_code
    for path in ("/api/recordings", "/api/settings/server", "/api/settings", "/app.js"):
        assert outside(path) in (302, 303, 401, 403), f"{path}: {outside(path)}"
    listen = {x.laddr.ip for x in psutil.net_connections("tcp") if x.status == "LISTEN" and x.laddr.port in (c.PORT, c.WORKER_PORT, c.MANAGER_PORT)}
    assert listen == {"127.0.0.1"}, listen
    assert requests.get(f"http://127.0.0.1:{c.MANAGER_PORT}/status", timeout=5).status_code == 403
    ok("밖에서 온 요청은 막힘, 127.0.0.1에만 열림, 열쇠 없이는 관리 프로그램을 못 씀")

    password = "ci-only-" + os.urandom(6).hex()
    assert web.put(BASE + "/api/remote/password", json={"password": password}, headers={"Origin": BASE}, timeout=20).ok
    assert outside("/api/recordings") in (401, 403)
    phone = {**out, "Origin": "https://" + out["Host"]}

    def login(word: str):
        return requests.post(BASE + "/login", data={"password": word}, headers=phone, allow_redirects=False, timeout=20)
    bad = login("wrong-password")
    assert bad.status_code == 401 and not bad.headers.get("set-cookie"), (bad.status_code, dict(bad.headers))
    good = login(password)
    cookie = (good.headers.get("set-cookie") or "").split(";")[0]
    assert good.status_code == 303 and cookie, (good.status_code, dict(good.headers))
    assert requests.get(BASE + "/api/recordings", headers={**out, "Cookie": cookie}, timeout=10).status_code == 200
    ok("밖에서는 맞는 비밀번호로만 들어옴")

    js = web.get(BASE + "/settings.js", timeout=10)
    assert "javascript" in js.headers["content-type"] and "이 PC" in js.text and "vn.sh" not in js.text
    ok("화면 글과 파일 종류")

    system = Path(os.environ["SYSTEMROOT"]) / "System32/icacls.exe"
    for f in (c.AUTH, c.DATA / "manager.key", c.ROOT / ".env", c.DATA):
        text = subprocess.run([str(system), str(f)], capture_output=True, text=True, errors="replace").stdout
        assert text and not re.search(r"\\Users:|Everyone:|Authenticated Users:", text), text
    ok("비밀 파일은 이 사용자만")


def stt() -> None:
    data = WAV.read_bytes()
    with wave.open(str(WAV)) as w:
        sec = w.getnframes() / w.getframerate()
    up = web.post(BASE + "/api/uploads", data={"filename": "한글 이름.wav", "size": len(data), "num_speakers": 2, "stt_langs": "ko,ja,en"}, timeout=30)
    up.raise_for_status()
    uid = up.json()["upload_id"]
    web.put(f"{BASE}/api/uploads/{uid}", params={"offset": 0}, data=data, timeout=60).raise_for_status()
    rec = web.post(f"{BASE}/api/uploads/{uid}/finish", timeout=60).json()["id"]
    KEEP.write_text(rec)
    t0 = time.monotonic()
    recording(rec, "recorded")
    ok(f"받아쓰기 프로그램이 저절로 켜지고({time.monotonic() - t0:.0f}초) 올린 파일을 바꿈 (ffmpeg, 한글 파일 이름)")
    t0 = time.monotonic()
    web.post(f"{BASE}/api/recordings/{rec}/transcribe", data={"langs": "ko,ja,en", "num_speakers": 2}, timeout=30).raise_for_status()
    r = recording(rec, "done")
    took = time.monotonic() - t0
    for ln in r["lines"]:
        print("  ", ln["speaker"], round(ln["start"], 1), ln.get("lang"), ln["text"])
    heard(" ".join(ln["text"] for ln in r["lines"]), 4)
    res = json.loads((c.DATA / "transcripts" / f"{rec}.json").read_text(encoding="utf-8"))
    assert res.get("words") and all(w["end"] >= w["start"] for w in res["words"]), "낱말 시각이 없음"
    state = web.get(BASE + "/api/stt/status?notes=1", timeout=10).json()
    model = c.read_json(c.ENGINE)["model"]
    assert state["engine"] == "whisper" and state["reason"].startswith(f"{model}, CPU"), state
    ok(f"받아쓰기와 낱말 시각: {state['reason']}, 소리 {sec:.0f}초를 {took:.1f}초에 (스레드 {os.cpu_count()}개, 켜는 시간 포함)")


def speakers() -> None:
    r = recording(KEEP.read_text(), "done")
    got = {ln["speaker"] for ln in r["lines"]}
    assert len(got) == 2, f"두 목소리를 나누지 못함: {got}"
    # 앞부분에서만 나오는 말과 둘째 목소리의 말이 서로 다른 화자여야 한다
    who = {}
    for word in ("morning", "budget"):
        who[word] = next((ln["speaker"] for ln in r["lines"] if word in ln["text"].lower()), None)
    assert who["morning"] and who["budget"] and who["morning"] != who["budget"], who
    ok("화자 둘을 나눔")


class FakeOllama(BaseHTTPRequestHandler):
    """정해진 답만 준다. 무엇을 물었는지는 asked에 남긴다"""
    asked: list = []
    protocol_version = "HTTP/1.1"

    def answer(self, d: dict, kind: str = "application/json") -> None:
        data = (json.dumps(d, ensure_ascii=False) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer({"version": "0"} if self.path == "/api/version" else {"models": [{"name": "gemma4:12b", "model": "gemma4:12b", "size": 1}]} if self.path == "/api/tags" else {"models": []})

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append((self.path, d))
        if self.path == "/api/generate":
            if "제목: (회의의 주제" in d.get("prompt", ""):
                text = "제목: 가짜 회의\n핵심:\n- 새 서버 일정을 정했다\n결정: 없음\n할 일: 없음\n짧은 글: 새 서버 일정을 이야기했다"
            else:
                text = "### 새 서버 일정\n- 배경: 주간 회의\n- 내용: 서버를 바꾸는 일정을 확인했다\n\n### 결정 사항\n- 없음\n\n### 할 일\n- 없음"
            self.answer({"response": text, "done": True})
        else:
            text = '{"terms": []}' if isinstance(d.get("format"), dict) else "가짜 번역이에요"
            self.answer({"message": {"role": "assistant", "content": text}, "done": True, "done_reason": "stop"}, "application/x-ndjson")

    def log_message(self, *args):
        pass


def fake_ollama() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 11434), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def llm() -> None:
    fake_ollama()
    assert web.post(f"{BASE}/api/recordings/{KEEP.read_text()}/summary", timeout=30).status_code == 409
    ok("요약·번역을 빼고 설치하면 요약은 꺼져 있음")
    c.write_json(c.CONF, {"llm": True})
    vn("restart", "--local")
    rec = KEEP.read_text()
    web.post(f"{BASE}/api/recordings/{rec}/reprocess", data={"langs": "ko,ja,en"}, timeout=30).raise_for_status()
    r = recording(rec, "done")
    tr = [ln for ln in r["lines"] if ln.get("lang") == "en"]
    assert tr and all("가짜 번역" in (ln.get("tr") or "") for ln in tr), r["lines"]
    ok(f"외국어 {len(tr)}줄에 번역이 붙음 (가짜 Ollama)")
    web.post(f"{BASE}/api/recordings/{rec}/summary", timeout=30).raise_for_status()
    r = recording(rec, "done")
    assert not r.get("summary_error") and "새 서버 일정" in json.dumps(r["summaries"], ensure_ascii=False), (r.get("summary_error"), r["summaries"])
    assert all(d.get("model") == "gemma4:12b" for _, d in FakeOllama.asked)
    ok("간략·상세 요약 (가짜 Ollama)")


def live() -> None:
    """브라우저처럼 소리를 제 속도로 보내 실시간 받아쓰기와 번역을 본다"""
    from websockets.sync.client import connect
    fake_ollama()
    with wave.open(str(WAV)) as w:
        pcm = w.readframes(w.getnframes())
    step, seen, first, done = 3200, [], None, None
    with connect(f"ws://127.0.0.1:{c.PORT}/ws/stream?mode=translate&langs=ko,en", origin=BASE, max_size=None, proxy=None) as ws:
        t0 = time.monotonic()

        def read():
            nonlocal first, done
            for m in ws:
                d = json.loads(m)
                seen.append(d)
                if first is None and d.get("type") == "update" and re.search(r"[A-Za-z]{3}", json.dumps(d.get("lines") or "") + str(d.get("partial") or "")):
                    first = time.monotonic() - t0
                if d.get("type") == "final":
                    done = d
                    return
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        for i in range(0, len(pcm), step):
            ws.send(pcm[i:i + step])
            time.sleep(max(0.0, t0 + (i + step) / 32000 - time.monotonic()))
        said = time.monotonic() - t0
        ws.send(json.dumps({"type": "stop"}))
        reader.join(120)
        took = time.monotonic() - t0 - said
    assert done, f"끝나지 않음: {seen[-3:]}"
    rec = done["id"]
    recording(rec, "done")
    res = web.get(f"{BASE}/api/recordings/{rec}/translation", timeout=10).json()
    for ln in res["lines"]:
        print("  ", round(ln["start"], 1), ln.get("lang"), ln["text"], "->", ln.get("tr"))
    heard(" ".join(ln["text"] for ln in res["lines"]), 3)
    assert any("가짜 번역" in (ln.get("tr") or "") for ln in res["lines"]), "실시간 번역이 붙지 않음"
    ok(f"실시간 받아쓰기와 번역: 첫 영어 글 {first and round(first, 1)}초, 멈춘 뒤 마무리 {took:.1f}초 (tiny, CPU)")


def stop() -> None:
    for _ in range(80):
        if not c.alive("worker"):
            break
        time.sleep(0.5)
    assert not c.alive("worker"), "다 썼는데 받아쓰기 프로그램이 꺼지지 않음"
    ok("쓰고 나면 받아쓰기 프로그램이 저절로 꺼짐")
    t0 = time.monotonic()
    vn("worker", "start")
    assert c.alive("worker")
    print(f"  받아쓰기 프로그램을 켜는 데 {time.monotonic() - t0:.1f}초")
    vn("status")
    t0 = time.monotonic()
    vn("stop")
    took, left = time.monotonic() - t0, ours()
    assert not left and not list(c.RUN.glob("*.pid")), left
    assert "Finished server process" in c.log_file("server").read_text(encoding="utf-8"), "웹 서버가 스스로 끝나지 못함"
    ok(f"모두 끄기 {took:.1f}초, 남은 프로그램 없음")
    v = subprocess.run([str(c.TOOLS / "cloudflared.exe"), "--version"], capture_output=True, text=True)
    assert v.returncode == 0, v.stderr
    ok(v.stdout.strip())


try:
    {"server": server, "stt": stt, "speakers": speakers, "llm": llm, "live": live, "stop": stop}[STAGE]()
except BaseException:
    for name in ("server", "worker", "manager"):
        f = c.log_file(name)
        if f.exists():
            print(f"---- {name} ----\n" + "\n".join(f.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]), flush=True)
    raise
