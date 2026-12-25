"""설정 화면의 [켜기]·[끄기]를 맡는 작은 관리 프로그램 (macOS에서 ./vn.sh manager start 로 켠다. vn.sh start가 함께 켠다).

웹 서버는 컨테이너 안이라 맥의 프로그램을 켜고 끌 수 없다. 여기서 정해진 vn.sh 명령 네 가지만 대신 실행한다.
127.0.0.1에만 열고, data/manager.key(권한 600)의 값을 아는 웹 서버만 부를 수 있다. 주소 말고는 아무 값도 받지 않는다.
받아쓰기 프로그램(워커)은 평소에 꺼 두고 웹 서버가 필요할 때 여기에 켜 달라고 한다 (server/power.py). 이 프로그램은 모델을 올리지 않아 가볍다. 표준 라이브러리만 쓴다.
"""
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KEY_FILE = ROOT / "data" / "manager.key"
PORT, WORKER_PORT = int(os.environ.get("MANAGER_PORT", "8094")), int(os.environ.get("WORKER_PORT", "8096"))
PIDS = {"worker": ROOT / "data/worker/worker.pid", "tunnel": Path("/tmp/vn_cf_tunnel.pid"), "watch": Path("/tmp/vn_cf_watch.pid")}
COMMANDS = {f"/{name}/{act}": (name, act) for name in ("worker", "tunnel") for act in ("start", "stop")}
HOST = re.compile(r"(127\.0\.0\.1|localhost|host\.docker\.internal)(:\d+)?")
VN = [str(ROOT / "vn.sh")]  # Windows에서는 windows/manager.py가 windows/vn.py로 바꾼다
BUSY: dict = {}    # 하는 중인 일 {worker|tunnel: start|stop}
FAILED: dict = {}  # 마지막으로 실패한 까닭
_lock = threading.Lock()


def key() -> str:
    try:
        fd = os.open(str(KEY_FILE), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        os.chmod(str(KEY_FILE), 0o600)
    return KEY_FILE.read_text().strip()


def alive(name: str) -> bool:
    """적어 둔 pid가 살아 있나. 맥을 다시 켜면 같은 번호를 다른 프로그램이 쓸 수 있어 워커는 명령까지 본다"""
    try:
        pid = int(PIDS[name].read_text())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return name != "worker" or "worker.app:app" in subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout


def worker_ready() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{WORKER_PORT}/health", timeout=2) as r:
            return bool(json.load(r).get("ok"))
    except (OSError, ValueError):
        return False


def state(name: str) -> dict:
    """on | off | starting | stopping | retry(터널 감시가 다시 시도하는 중) | failed"""
    doing = BUSY.get(name)
    if doing:
        return {"state": "starting" if doing == "start" else "stopping"}
    if alive(name):
        return {"state": "on" if name == "tunnel" or worker_ready() else "starting"}
    if name == "tunnel" and alive("watch"):
        return {"state": "retry", "error": FAILED.get(name)}
    return {"state": "failed", "error": FAILED[name]} if FAILED.get(name) else {"state": "off"}


def run(name: str, act: str) -> None:
    try:
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:  # 파이프로 받으면 뒤에 남는 프로그램 때문에 끝나지 않는다
            code = subprocess.run([*VN, name, act], cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, start_new_session=True).returncode
            out.seek(0)
            lines = [x.strip() for x in out.read().splitlines() if x.strip()]
        print(f"{name} {act} -> {code}", flush=True)
        if act == "start" and (code or not alive(name)):
            FAILED[name] = " ".join(lines[-3:])[-300:] or "켜지 못했어요"
    except OSError as e:
        FAILED[name] = str(e)[:300]
    finally:
        BUSY.pop(name, None)


class Handler(BaseHTTPRequestHandler):
    def answer(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self) -> bool:
        ok = HOST.fullmatch(self.headers.get("Host", "")) and hmac.compare_digest(self.headers.get("X-VN-Key", "").encode(), KEY.encode())
        if not ok:
            self.answer(403, {"error": "허용하지 않은 요청이에요"})
        return bool(ok)

    def do_GET(self):
        if self.allowed():
            if self.path == "/status":
                self.answer(200, {"worker": state("worker"), "tunnel": state("tunnel")})
            else:
                self.answer(404, {"error": "없는 명령이에요"})

    def do_POST(self):
        if not self.allowed():
            return
        if self.path not in COMMANDS or self.headers.get("Content-Length", "0") != "0":
            self.answer(404, {"error": "없는 명령이에요"})
            return
        name, act = COMMANDS[self.path]
        with _lock:
            if BUSY.get(name):
                self.answer(409, {"error": "앞서 누른 일을 하는 중이에요"})
                return
            BUSY[name] = act
            FAILED.pop(name, None)
        threading.Thread(target=run, args=(name, act), daemon=True).start()
        self.answer(200, state(name))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    KEY = key()
    os.environ["PATH"] = ":".join(dict.fromkeys(["/opt/homebrew/bin", "/usr/local/bin", *os.environ.get("PATH", "/usr/bin:/bin").split(":")]))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        sys.exit(f"관리 프로그램을 켜지 못했어요 (포트 {PORT}): {e}")
    server.serve_forever()
