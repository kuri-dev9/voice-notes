"""받아쓰기 프로그램(워커)을 쓸 때만 켜고, Ollama 모델은 다 쓰면 바로 내린다.

- 워커가 필요한 일은 use() 안에서 한다: 꺼져 있으면 맥의 관리 프로그램(manager.py)에 켜 달라고 하고 준비될 때까지 기다린다.
- rest()가 10초마다 본다: 녹음·글 만들기·요약이 하나도 없이 IDLE_SEC이 지나면 프로세스를 통째로 끈다 (메모리 약 2.5GB).
  "지금 끄는 중인가"와 "새 일이 들어왔나"는 같은 잠금(_gate) 안에서 보고, 하나라도 확실하지 않으면 끄지 않는다.
- 설정의 "쓸 때만 켜기"를 끄면 둘 다 하지 않는다.
"""
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from server import settings

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
WORKER_URL = os.environ.get("WORKER_URL", "http://host.docker.internal:8096").rstrip("/")
MANAGER_URL = os.environ.get("MANAGER_URL", "http://host.docker.internal:8094").rstrip("/")
IDLE_SEC = float(os.environ.get("WORKER_IDLE_SEC", "180"))
CHECK_SEC = min(10.0, IDLE_SEC / 4)
START_SEC = 600.0   # 켜지기를 기다리는 한도. 처음에는 모델을 내려받는다 (실패하면 관리 프로그램이 바로 알려 준다)
WORKER_OFF = "받아쓰기 프로그램이 꺼져 있어요. [설정] → [기본]에서 켜 주세요"
MANAGER_OFF = "관리 프로그램이 꺼져 있어요. 터미널의 voice-notes 폴더에서 ./vn.sh start 를 한 번 실행해 주세요"


class Failed(RuntimeError):
    """켜거나 끄지 못했다. code: 화면에 줄 HTTP 상태"""
    def __init__(self, text: str, code: int = 503):
        super().__init__(text)
        self.code = code


_gate = threading.RLock()
_using = 0                  # 워커를 쓰고 있거나 켜지기를 기다리는 일의 수
_last = time.monotonic()    # 마지막으로 쓴 때


def auto() -> bool:
    return settings.load().get("worker_auto", True) is not False


# ---------- 상태 ----------
def manager(method: str, path: str) -> dict:
    """맥의 관리 프로그램에 묻거나 시킨다"""
    try:
        r = requests.request(method, MANAGER_URL + path, timeout=(2, 6), headers={"X-VN-Key": (DATA_DIR / "manager.key").read_text().strip()})
        d = r.json()
    except (OSError, ValueError):  # requests의 오류도 OSError다
        raise Failed(MANAGER_OFF)
    if not r.ok:
        raise Failed(str(d.get("error") or "켜고 끄지 못했어요"), 409 if r.status_code == 409 else 502)
    return d


def look() -> dict:
    """{"manager": 관리 프로그램이 답하나, "state": on|off|starting|stopping|failed, "error"}"""
    try:
        return {"manager": True, **manager("GET", "/status")["worker"]}
    except Failed:
        try:
            on = bool(requests.get(f"{WORKER_URL}/health", timeout=2).json().get("ok"))
        except (requests.RequestException, ValueError):
            on = False
        return {"manager": False, "state": "on" if on else "off"}


def usable(now: dict) -> bool:
    """지금 켜져 있거나, 필요할 때 저절로 켜질 수 있나 (아니면 화면이 꺼짐을 알린다)"""
    return now["state"] == "on" or (now["manager"] and auto() and now["state"] != "failed")


# ---------- 쓸 때 켜기 ----------
def ensure(stop: threading.Event | None = None, timeout: float = START_SEC) -> None:
    """켜져서 준비될 때까지 기다린다. 여럿이 함께 불러도 관리 프로그램이 하나만 켠다.
    켜지 못하면 Failed, 기다리다 stop이 켜지면 Stopped"""
    asked, end = False, time.monotonic() + timeout
    while True:
        if stop is not None and stop.is_set():
            raise settings.Stopped
        with _gate:
            now = look()
            if now["state"] == "on":
                return
            if not now["manager"]:
                raise Failed(MANAGER_OFF)
            if now["state"] in ("off", "failed"):
                if asked:
                    raise Failed("받아쓰기 프로그램을 켜지 못했어요" + (f": {now['error']}" if now.get("error") else ""))
                if not auto():
                    raise Failed(WORKER_OFF)
                try:
                    manager("POST", "/worker/start")
                    asked = True
                except Failed as e:
                    if e.code != 409:  # 409: 방금 다른 쪽이 켜거나 끄기 시작했다. 다시 본다
                        raise
        if time.monotonic() > end:
            raise Failed("받아쓰기 프로그램이 제때 켜지지 않았어요")
        time.sleep(0.3)


@contextmanager
def use(stop: threading.Event | None = None, timeout: float = START_SEC, wake: bool = True):
    """워커를 쓰는 동안. 꺼져 있으면 켜고, 이 안에서는 저절로 꺼지지 않는다. wake=False: 켜져 있을 때만 쓸 일 (켜지는 않는다)"""
    global _using, _last
    with _gate:
        _using += 1
    try:
        if wake:
            ensure(stop, timeout)
        yield
    finally:
        with _gate:
            _using -= 1
            _last = time.monotonic()


# ---------- 안 쓰면 끄기 ----------
def rest(busy) -> bool:
    """쉬고 있으면 끈다. busy(): 하고 있는 일(녹음·글 만들기·요약 등)이 있으면 참"""
    global _last
    with _gate:
        if _using or busy():
            _last = time.monotonic()
            return False
        if time.monotonic() - _last < IDLE_SEC or not auto():
            return False
        now = look()
        if not now["manager"] or now["state"] != "on":
            return False
        # 워커에게도 묻는다: 이 서버를 거치지 않은 일도 끊지 않게. 답이 없거나 예전 버전이면 끄지 않는다
        r = requests.get(f"{WORKER_URL}/busy", timeout=3)
        r.raise_for_status()
        d = r.json()
        if d["busy"] or d["idle"] < IDLE_SEC or busy():
            return False
        manager("POST", "/worker/stop")
    print(f"[voice-notes] {IDLE_SEC:.0f}초 동안 쓰지 않아 받아쓰기 프로그램을 껐어요", flush=True)
    return True


def stop_worker(busy) -> dict:
    """화면의 [끄기]. busy(): 끄면 안 되는 까닭"""
    with _gate:
        why = busy() or ("지금 쓰는 중이라 끌 수 없어요" if _using else None)
        if why:
            raise Failed(why, 409)
        return manager("POST", "/worker/stop")


def watch(busy) -> None:
    def loop():
        said = ""
        while True:
            time.sleep(CHECK_SEC)
            try:
                rest(busy)
                said = ""
            except Exception as e:
                if str(e) != said:  # 같은 오류를 10초마다 적지 않는다
                    said = str(e)
                    print(f"[voice-notes] 받아쓰기 프로그램을 끌지 확인하지 못해 그대로 둬요: {type(e).__name__}: {e}", flush=True)
    threading.Thread(target=loop, name="worker-rest", daemon=True).start()


# ---------- 꺼져 있을 때도 보여 줄 값 ----------
_info_lock = threading.Lock()


def info(name: str, path: str, timeout: float) -> dict | None:
    """워커가 켜져 있으면 물어보고 적어 두고, 꺼져 있으면 지난번에 적어 둔 값을 준다 (보는 것만으로는 켜지 않는다)"""
    file = DATA_DIR / "worker_info.json"
    with _info_lock:
        try:
            saved = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
    try:
        r = requests.get(WORKER_URL + path, headers={"X-Voice-Notes": "1"}, timeout=(2, timeout))
        r.raise_for_status()
        got = r.json()
    except (requests.RequestException, ValueError):
        return saved.get(name)
    if got != saved.get(name):
        keep(name, got)
    return got


def keep(name: str, value: dict) -> None:
    file = DATA_DIR / "worker_info.json"
    with _info_lock:
        try:
            saved = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        tmp = file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({**saved, name: value}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(file)


# ---------- Ollama 모델 내리기 ----------
_ol_lock = threading.Lock()
_ol_jobs = 0                              # Ollama를 쓸 수 있는 일(요약·번역)의 수
_ol_used: set[tuple[str, str]] = set()    # 그동안 실제로 부른 (주소, 모델)


def ollama_used(url: str, model: str) -> None:
    with _ol_lock:
        if _ol_jobs:
            _ol_used.add((url, model))


def ollama_begin() -> None:
    global _ol_jobs
    with _ol_lock:
        _ol_jobs += 1


def ollama_end() -> None:
    """마지막 일이 끝났으면 쓴 모델을 바로 내리게 한다. Ollama는 하고 있는 요청이 있으면 그것을 마친 뒤에 내린다"""
    global _ol_jobs
    with _ol_lock:
        _ol_jobs -= 1
        if _ol_jobs or not _ol_used:
            return
        used = list(_ol_used)
        _ol_used.clear()

    def drop():
        for url, model in used:
            try:
                r = requests.post(f"{url}/api/generate", json={"model": model, "keep_alive": 0}, timeout=(3, 30))
                print(f"[voice-notes] Ollama 모델 내리기 {model}: {r.status_code}", flush=True)
            except requests.RequestException as e:
                print(f"[voice-notes] Ollama 모델을 내리지 못함 (잠시 뒤 저절로 내려가요): {e}", flush=True)
    threading.Thread(target=drop, daemon=True).start()


@contextmanager
def ollama():
    """이 안에서 부른 Ollama 모델은 다 끝난 뒤 한 번에 내린다 (상세 → 간략 → 용어집처럼 이어지는 동안은 그대로 둔다)"""
    ollama_begin()
    try:
        yield
    finally:
        ollama_end()
