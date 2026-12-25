"""Windows용 프로그램이 함께 쓰는 것: 폴더, .env, 프로세스 확인, 비밀 파일."""
import csv
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
DATA, TOOLS = ROOT / "data", ROOT / "tools"
RUN = DATA / "run"                 # pid, 끄라는 표시, 로그
AUTH, TUNNEL = DATA / "auth.json", DATA / "tunnel.json"
CONF = DATA / "win.json"           # 설치할 때 고른 것 {"llm": 요약·번역을 하나}
ENGINE = DATA / "worker" / "engine.json"
WIN = sys.platform == "win32"
HIDDEN = 0x08000000 if WIN else 0  # CREATE_NO_WINDOW: 검은 창을 띄우지 않는다
ROLES = ("server", "worker", "manager", "watch")


# ---------- 설정 ----------
def read_json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path: Path, d: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    for i in range(20):  # 읽고 있으면 바꿔치기가 잠깐 막힌다
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.05)


def dotenv() -> dict[str, str]:
    """.env에 적은 값 (메모장이 붙이는 BOM도 된다). 빈 값은 적지 않은 것으로 본다"""
    out = {}
    try:
        lines = (ROOT / ".env").read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return out
    for ln in lines:
        m = re.match(r"\s*([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", ln)
        if not m:
            continue
        v = m[2]
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        else:
            v = re.sub(r"(^|\s+)#.*$", "", v)
        out[m[1]] = v.replace("host.docker.internal", "127.0.0.1")
    return {k: v for k, v in out.items() if v}


def port(name: str, default: int) -> int:
    v = dotenv().get(name, "")
    return int(v) if v.isdigit() else default


PORT, WORKER_PORT, MANAGER_PORT = port("VOICE_NOTES_PORT", 8095), port("WORKER_PORT", 8096), port("MANAGER_PORT", 8094)


def compose_defaults() -> dict[str, str]:
    """맥과 같은 기본값: docker-compose.yml의 - 이름=${이름:-기본값}"""
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    return {m[1]: m[2] for m in re.finditer(r"^\s*- (\w+)=\$\{\1:-([^}]*)\}\s*$", text, re.M)}


def base_env() -> dict[str, str]:
    path = [str(TOOLS), str(Path(sys.executable).parent), os.environ.get("PATH", "")]
    return {**os.environ, "PATH": os.pathsep.join(path), "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "VN_OS": "windows",
            # 회사 프록시를 쓰는 PC에서도 프로그램끼리는 바로 이야기하게
            "NO_PROXY": "127.0.0.1,localhost,::1"}


def server_env() -> dict[str, str]:
    mine, d = dotenv(), compose_defaults()
    d["OLLAMA_URL"] = "http://127.0.0.1:11434"
    if read_json(CONF).get("llm") is False:  # 요약·번역을 빼고 설치했다
        d.update(SUMMARY_BACKEND="off", TRANSLATE_BACKEND="off")
    if read_json(ENGINE).get("device") != "cuda":  # CPU는 한 번 받아쓰는 데 오래 걸려 덜 자주 한다
        d.update(STREAM_TICK_SEC="4.0", STREAM_TRANSLATE_TICK_SEC="4.0")
    d.update({k: v for k, v in mine.items() if not k.startswith("WORKER_") and k != "HF_TOKEN"})
    return {**base_env(), **d, "DATA_DIR": str(DATA), "PUBLIC_DIR": str(DATA / "cache" / "public"),
            "WORKER_URL": f"http://127.0.0.1:{WORKER_PORT}", "MANAGER_URL": f"http://127.0.0.1:{MANAGER_PORT}"}


def worker_env() -> dict[str, str]:
    """.env의 키나 토큰은 워커에 넘기지 않는다 (WORKER_*와 HF_TOKEN만)"""
    mine = {k: v for k, v in dotenv().items() if k.startswith("WORKER_") or k == "HF_TOKEN"}
    return {**base_env(), "WORKER_DRAFT_MT": "off", **mine}


def manager_env() -> dict[str, str]:
    return {**base_env(), "MANAGER_PORT": str(MANAGER_PORT), "WORKER_PORT": str(WORKER_PORT)}


# ---------- 프로세스 ----------
def python(window: bool = False) -> str:
    """python.exe (window면 검은 창이 없는 pythonw.exe)"""
    here = Path(sys.executable)
    other = here.with_name("pythonw.exe" if window else "python.exe")
    return str(other if WIN and other.exists() else here)


def pid_file(name: str) -> Path:
    return RUN / f"{name}.pid"


def keep_pid(name: str, pid: int) -> None:
    write_json(pid_file(name), {"pid": pid, "created": psutil.Process(pid).create_time()})


def looks_like(name: str, args: list[str]) -> bool:
    if name == "tunnel":
        return "--url" in args and f"http://127.0.0.1:{PORT}" in args and Path(args[0]).stem.lower() == "cloudflared"
    return "windows.run" in args and args[-1] == name


def process(name: str) -> psutil.Process | None:
    """적어 둔 프로세스. PC를 다시 켜면 같은 번호를 다른 프로그램이 쓸 수 있어 켜진 때와 명령까지 본다"""
    d = read_json(pid_file(name))
    try:
        p = psutil.Process(int(d["pid"]))
        if abs(p.create_time() - float(d["created"])) < 2 and p.is_running() and p.status() != psutil.STATUS_ZOMBIE and looks_like(name, p.cmdline()):
            return p
    except (KeyError, TypeError, ValueError, psutil.Error):
        pass
    return None


def alive(name: str) -> bool:
    return process(name) is not None


def kill_tree(p: psutil.Process) -> None:
    try:
        every = [*p.children(recursive=True), p]
    except psutil.Error:
        return
    for x in every:
        try:
            x.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(every, timeout=5)


def stop_file(name: str) -> Path:
    return RUN / f"{name}.stop"


def end(name: str, wait: float = 10) -> None:
    """먼저 스스로 끝내라고 하고(windows/run.py가 이 파일을 본다), 안 끝나면 강제로 끝낸다"""
    p = process(name)
    if p is not None:
        if name in ROLES:
            stop_file(name).touch()
            try:
                p.wait(wait)
            except psutil.Error:  # TimeoutExpired도 여기
                pass
        if p.is_running():
            kill_tree(p)
        if name == "worker":  # 켜는 도중에 끈 것을 그래픽카드 때문에 멈춘 것으로 세지 않게
            (DATA / "worker" / "gpu.trying").unlink(missing_ok=True)
    stop_file(name).unlink(missing_ok=True)
    pid_file(name).unlink(missing_ok=True)


def log_file(name: str) -> Path:
    return DATA / "worker" / "worker.log" if name == "worker" else RUN / f"{name}.log"


def spawn(args: list[str], log: Path, env: dict, fresh: bool = False) -> subprocess.Popen:
    """뒤에서 돈다. 부른 프로그램이나 터미널이 끝나도 남는다"""
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log.stat().st_size > 5_000_000:
            log.replace(log.with_suffix(".old.log"))
    except OSError:
        pass
    with open(log, "wb" if fresh else "ab") as out:
        return subprocess.Popen(args, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=(HIDDEN | 0x200) if WIN else 0, start_new_session=not WIN)  # 0x200: CREATE_NEW_PROCESS_GROUP


def spawn_role(name: str) -> subprocess.Popen:
    env = {"server": server_env, "worker": worker_env}.get(name, manager_env)()
    stop_file(name).unlink(missing_ok=True)
    return spawn([python(), "-m", "windows.run", name], log_file(name), env)


# ---------- 비밀 파일 ----------
def private(path: Path) -> bool:
    """이 사용자(와 Windows 시스템·관리자)만 읽게 한다. 폴더면 안에 새로 생기는 것도"""
    if not path.exists():
        return True
    if not WIN:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
        return True
    system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    try:
        out = subprocess.run([str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace", creationflags=HIDDEN).stdout
        sid = next(csv.reader([out.strip()]))[-1]
        if not re.fullmatch(r"S-1-[\d-]+", sid):
            return False
        kind = ":(OI)(CI)F" if path.is_dir() else ":F"
        r = subprocess.run([str(system / "icacls.exe"), str(path), "/inheritance:r", "/grant:r", *(f"*{s}{kind}" for s in (sid, "S-1-5-18", "S-1-5-32-544")), "/Q"],
                           capture_output=True, creationflags=HIDDEN)
        return r.returncode == 0
    except (OSError, StopIteration, IndexError):
        return False
