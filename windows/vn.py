"""Windows에서 켜고 끈다 (맥의 vn.sh와 같은 일). 보통은 트레이 앱이 부른다.

  python windows\\vn.py start [--local]   관리 프로그램 -> 웹 서버 -> 외부 주소와 감시 (--local이면 외부 주소는 건드리지 않음)
  python windows\\vn.py stop              외부 주소, 웹 서버, 워커, 관리 프로그램을 모두 끈다
  python windows\\vn.py restart [--local] .env를 바꾼 뒤 다시 켠다 (외부 주소는 유지)
  python windows\\vn.py status | busy | url | secure
  python windows\\vn.py worker|manager start|stop|restart
  python windows\\vn.py tunnel start|stop|restart|status
"""
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[0] = str(ROOT)  # windows/가 아니라 voice-notes 폴더에서 찾는다
os.chdir(ROOT)

from windows import common as c  # noqa: E402
from windows import tunnel  # noqa: E402

WORDS = {"recording": "녹음하거나 마무리하는 중", "finishing": "녹음하거나 마무리하는 중", "summarizing": "요약하거나 번역하는 중",
         "queued": "글을 만드는 중", "transcribing": "글을 만드는 중", "converting": "글을 만드는 중"}


def tail(name: str, n: int = 15) -> str:
    try:
        return "\n".join(c.log_file(name).read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def wait_ready(name: str, gone, ok, sec: float) -> None:
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if ok():
            return
        if gone():
            print(tail(name), file=sys.stderr)
            sys.exit(f"{name}을(를) 켜지 못했어요. {tail(name, 1).strip()[-200:]} (기록: {c.log_file(name)})")
        time.sleep(0.3)
    sys.exit(f"{name}이(가) 제때 켜지지 않았어요 (기록: {c.log_file(name)})")


def launch(name: str, ok, sec: float) -> None:
    p = c.spawn_role(name)
    wait_ready(name, lambda: p.poll() is not None, ok, sec)


def worker_ok() -> bool:
    try:
        with tunnel.HERE.open(f"http://127.0.0.1:{c.WORKER_PORT}/health", timeout=2) as r:
            return b'"ok":true' in r.read().replace(b" ", b"")
    except OSError:
        return False


def start_worker() -> None:
    if c.alive("worker"):  # 켜지는 중이면 함께 기다린다
        wait_ready("worker", lambda: not c.alive("worker"), worker_ok, 600)
        print("받아쓰기 프로그램 이미 실행 중")
        return
    launch("worker", worker_ok, 600)
    print("받아쓰기 프로그램 준비 완료")


def start_manager() -> None:
    if not c.alive("manager"):
        launch("manager", lambda: c.alive("manager") and (c.DATA / "manager.key").exists(), 20)
        print("관리 프로그램 시작")


def start_server() -> None:
    if c.alive("server") and tunnel.web_up():
        return
    c.end("server")
    if tunnel.web_up():
        sys.exit(f"포트 {c.PORT}을 다른 프로그램이 쓰고 있어요. .env의 VOICE_NOTES_PORT를 바꾼 뒤 다시 켜 주세요")
    launch("server", lambda: c.alive("server") and tunnel.web_up(), 90)


def start_watch() -> None:
    if not c.alive("watch"):
        c.spawn_role("watch")
        for _ in range(40):
            if c.alive("watch"):
                return
            time.sleep(0.1)


def open_ollama() -> None:
    """요약·번역에 쓰는 Ollama가 꺼져 있으면 뒤에서 켠다 (모델을 올리지는 않는다)"""
    if c.read_json(c.CONF).get("llm") is False:
        return
    try:
        tunnel.HERE.open("http://127.0.0.1:11434/api/version", timeout=2).close()
        return
    except OSError:
        pass
    exe = shutil.which("ollama") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe")
    if Path(exe).exists():
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONUNBUFFERED")}
        c.spawn([exe, "serve"], c.log_file("ollama"), env)


def secure() -> None:
    """data 폴더(녹음, 비밀번호, 열쇠)와 .env를 이 사용자만 읽게"""
    c.RUN.mkdir(parents=True, exist_ok=True)
    if not all([c.private(c.DATA), c.private(ROOT / ".env")]):
        print("주의: 이 사용자만 읽게 하는 설정을 하지 못했어요 (data 폴더, .env)", file=sys.stderr)


def prepare() -> None:
    secure()
    open_ollama()
    start_manager()
    if c.read_json(c.DATA / "settings.json").get("worker_auto") is False:
        start_worker()


def open_tunnel() -> None:
    if not tunnel.may():
        print(f"외부 주소는 켜지 않았어요: 아직 비밀번호가 없어요. http://localhost:{c.PORT} 의 [설정] → [휴대폰]에서 정해 주세요.")
        return
    try:
        tunnel.ensure()
    except tunnel.Failed as e:
        print(e, file=sys.stderr)
    tunnel.save()
    start_watch()


def stop_tunnel() -> None:
    c.end("watch", 3)  # 감시가 먼저: 터널을 다시 띄우지 않게
    tunnel.stop()


def busy() -> str:
    try:
        now = {r.get("status") for r in tunnel.get("/api/recordings")}
    except (OSError, ValueError, AttributeError):
        return ""
    return next((text for k, text in WORDS.items() if k in now), "")


def status() -> None:
    print("받아쓰기 프로그램:", "실행 중" if c.alive("worker") else "꺼짐 (쉬는 중이면 정상이에요: 필요할 때 저절로 켜져요)")
    print("관리 프로그램:    ", "실행 중" if c.alive("manager") else "꺼짐")
    print("웹 서버:          ", f"http://localhost:{c.PORT}" + ("" if tunnel.web_up() else " (응답 없음)"))
    if c.alive("tunnel"):
        print("외부 주소:        ", tunnel.url() or "받는 중", "(응답 OK)" if tunnel.is_open() else "(준비하는 중)" if tunnel.is_new() else "(응답 없음)")
    else:
        print("외부 주소:        ", "다시 시도하는 중" if c.alive("watch") else "꺼짐")


def main(args: list[str]) -> None:
    what, rest = (args[0] if args else ""), args[1:]
    if what == "start":
        print("[1/2] 준비하는 중...")
        prepare()
        print("[2/2] 화면을 켜는 중...")
        start_server()
        if "--local" not in rest:
            open_tunnel()
        status()
    elif what == "stop":
        stop_tunnel()
        for name in ("server", "manager", "worker"):
            c.end(name)
        print("모두 껐어요")
    elif what == "restart":
        c.end("server")
        c.end("manager")
        c.end("worker")
        main(["start", *rest])
    elif what == "status":
        status()
    elif what == "secure":
        secure()
    elif what == "busy":
        print(busy())
    elif what == "url":
        print(tunnel.url() if c.alive("tunnel") else "")
    elif what in ("worker", "manager") and rest and rest[0] in ("start", "stop", "restart"):
        if rest[0] != "start":
            c.end(what)
        if rest[0] != "stop":
            {"worker": start_worker, "manager": start_manager}[what]()
    elif what == "tunnel" and (rest or ["start"])[0] in ("start", "stop", "restart", "status"):
        act = (rest or ["start"])[0]
        if act in ("stop", "restart"):
            stop_tunnel()
        if act in ("start", "restart"):
            open_tunnel()
        if act == "stop":
            print("외부 주소를 껐어요")
        else:
            status()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        if s is not None:
            s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    main(sys.argv[1:])
