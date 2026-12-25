"""설치한 Windows 폴더에서 진짜로 켜 보는 시험 (GitHub Actions에서만 쓴다: .github/workflows/windows.yml).

  python bench/scripts/win_ci.py <설치 폴더> <합성 음성.wav>

켜기 -> 저절로 켜지는 받아쓰기 프로그램 -> 올린 음성 받아쓰기와 화자 -> 로그인 차단 -> 파일 권한 -> 끄기. 외부 주소는 켜지 않는다.
"""
import json
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

DIR, WAV = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
if os.environ.get("CI") != "true":
    sys.exit("진짜 모델을 쓰는 시험이라 GitHub Actions에서만 돌려요")
sys.path.insert(0, str(DIR))
os.chdir(DIR)
import psutil  # noqa: E402
import requests  # noqa: E402

from win import common as c  # noqa: E402

BASE = f"http://127.0.0.1:{c.PORT}"
web = requests.Session()
web.trust_env = False


def vn(*a: str) -> str:
    r = subprocess.run([sys.executable, str(DIR / "win/vn.py"), *a], capture_output=True, text=True, encoding="utf-8", timeout=300)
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


def main() -> None:
    vn("start")
    h = web.get(BASE + "/health", timeout=10).json()
    assert h["ok"] and h["worker"]["usable"] and not h["worker"]["ok"], h
    assert not (c.TUNNEL.exists() or c.alive("tunnel") or c.alive("watch")), "비밀번호가 없는데 외부 주소를 켬"
    assert "아직 비밀번호가 없어요" in vn("tunnel", "start") and not c.alive("tunnel")
    ok("켜기. 비밀번호가 없으면 외부 주소는 켜지지 않음")

    out = {"Host": "abc.trycloudflare.com"}
    for path in ("/api/recordings", "/api/settings/server", "/api/settings"):
        code = web.get(BASE + path, headers=out, allow_redirects=False, timeout=10).status_code
        assert code in (401, 403), f"{path}: {code}"
    assert web.get(BASE + "/", headers=out, allow_redirects=False, timeout=10).status_code != 200 or "비밀번호" in web.get(BASE + "/", headers=out, timeout=10).text
    listen = {x.laddr.ip for x in psutil.net_connections("tcp") if x.status == "LISTEN" and x.laddr.port in (c.PORT, c.WORKER_PORT, c.MANAGER_PORT)}
    assert listen == {"127.0.0.1"}, listen
    assert requests.get(f"http://127.0.0.1:{c.MANAGER_PORT}/status", timeout=5).status_code == 403
    ok("밖에서 온 요청은 막힘, 127.0.0.1에만 열림, 열쇠 없이는 관리 프로그램을 못 씀")

    js = web.get(BASE + "/settings.js", timeout=10)
    assert "javascript" in js.headers["content-type"] and "이 PC" in js.text and "vn.sh" not in js.text
    ok("화면 글과 파일 종류")

    # 비밀번호를 정하면 밖에서 로그인할 수 있고, 틀리면 못 한다
    assert web.put(BASE + "/api/remote/password", json={"password": "ci-only-" + os.urandom(6).hex()}, headers={"Origin": BASE}, timeout=20).ok
    assert web.get(BASE + "/api/recordings", headers=out, allow_redirects=False, timeout=10).status_code in (401, 403)
    system = Path(os.environ["SYSTEMROOT"]) / "System32/icacls.exe"
    for f in (c.AUTH, c.DATA / "manager.key", c.ROOT / ".env", c.DATA):
        text = subprocess.run([str(system), str(f)], capture_output=True, text=True, errors="replace").stdout
        assert not re.search(r"\\Users:|Everyone:|Authenticated Users:", text), text
    ok("비밀 파일은 이 사용자만")

    data = WAV.read_bytes()
    with wave.open(str(WAV)) as w:
        sec = w.getnframes() / w.getframerate()
    up = web.post(BASE + "/api/uploads", data={"filename": "한글 이름.wav", "size": len(data), "num_speakers": 2, "stt_langs": "ko,ja,en"}, timeout=30)
    up.raise_for_status()
    uid = up.json()["upload_id"]
    web.put(f"{BASE}/api/uploads/{uid}", params={"offset": 0}, data=data, timeout=60).raise_for_status()
    rec = web.post(f"{BASE}/api/uploads/{uid}/finish", timeout=60).json()["id"]

    def wait(*want: str, limit: float = 300) -> dict:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            r = web.get(f"{BASE}/api/recordings/{rec}", timeout=30).json()
            if r["status"] in want:
                return r
            assert r["status"] != "error", r.get("error")
            time.sleep(1)
        raise AssertionError(f"{want}까지 {limit}초가 넘음: {r['status']}")
    wait("recorded")
    ok("받아쓰기 프로그램이 저절로 켜지고 올린 파일을 바꿈 (ffmpeg, 한글 파일 이름)")
    t0 = time.monotonic()
    web.post(f"{BASE}/api/recordings/{rec}/transcribe", data={"langs": "ko,ja,en", "num_speakers": 2}, timeout=30).raise_for_status()
    r = wait("done")
    print(f"  소리 {sec:.0f}초를 {time.monotonic() - t0:.0f}초에")
    for ln in r["lines"]:
        print("  ", ln["speaker"], round(ln["start"], 1), ln["text"])
    text = " ".join(ln["text"] for ln in r["lines"]).lower()
    hits = [w for w in ("meeting", "schedule", "server", "budget", "customer", "tomorrow", "network", "report") if w in text]
    assert len(hits) >= 3, f"받아쓴 글에 알아볼 낱말이 모자람: {hits}"
    assert len({ln["speaker"] for ln in r["lines"]}) == 2, "두 목소리를 나누지 못함"
    res = json.loads((c.DATA / "transcripts" / f"{rec}.json").read_text(encoding="utf-8"))
    assert res.get("words") and all(w["end"] >= w["start"] for w in res["words"]), "낱말 시각이 없음"
    ok("받아쓰기, 낱말 시각, 화자 둘")
    stt = web.get(BASE + "/api/stt/status?notes=1", timeout=10).json()
    assert stt["engine"] == "whisper" and stt["reason"].startswith("tiny, CPU"), stt
    ok("화면에 보일 엔진: " + stt["reason"])

    for _ in range(60):
        if not c.alive("worker"):
            break
        time.sleep(0.5)
    assert not c.alive("worker"), "다 썼는데 받아쓰기 프로그램이 꺼지지 않음"
    vn("worker", "start")
    assert c.alive("worker")
    vn("status")
    t0 = time.monotonic()
    vn("stop")
    left = ours()
    assert not left and not list(c.RUN.glob("*.pid")), left
    assert "Finished server process" in c.log_file("server").read_text(encoding="utf-8"), "웹 서버가 스스로 끝나지 못함"
    ok(f"쓰고 나면 저절로 꺼짐, 모두 끄기 {time.monotonic() - t0:.1f}초")
    v = subprocess.run([str(c.TOOLS / "cloudflared.exe"), "--version"], capture_output=True, text=True)
    assert v.returncode == 0, v.stderr
    ok(v.stdout.strip())


try:
    main()
except BaseException:
    for name in ("server", "worker", "manager"):
        f = c.log_file(name)
        if f.exists():
            print(f"---- {name} ----\n" + "\n".join(f.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]), flush=True)
    raise
