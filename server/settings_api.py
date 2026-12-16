"""설정 화면의 API. 바꾸기·연결·모델 받기는 이 노트북의 localhost에서만 (부르는 쪽이 only_this_mac을 준다)"""
import json
import os
import re
import shutil
import threading
from datetime import datetime, timezone

import requests
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from server import auth, settings
from server import translate as tr

LOCAL = "설정은 이 노트북에서 localhost 주소로 열었을 때만 바꿀 수 있어요"
WORKER_OFF = "받아쓰기 프로그램이 꺼져 있어요. [설정] → [기본]에서 켜 주세요"
MANAGER_URL = os.environ.get("MANAGER_URL", "http://host.docker.internal:8094").rstrip("/")
WORKER_HEAD = {"X-Voice-Notes": "1"}
REGISTRY = os.environ.get("OLLAMA_REGISTRY", "https://registry.ollama.ai").rstrip("/")
NAME = re.compile(r"(?:([a-z0-9][\w.-]{0,60})/)?([a-z0-9][\w.-]{0,80})(?::([\w.-]{1,80}))?", re.I)
HELLO = "안녕"
PULL: dict = {}   # 받는 중인 모델 하나 {name, status, done, total, state: running|done|stopped|error, error}
_pull_lock = threading.Lock()


class Change(BaseModel):
    summary_backend: str | None = None
    summary_model: str | None = None
    translate_model: str | None = None
    claude_model: str | None = None
    codex_model: str | None = None
    ollama_url: str | None = None
    ok: bool = False          # 주소를 이 맥 밖으로 바꿀 때 알림에 답했는지


class Connect(BaseModel):
    ok: bool = False          # "회의 글이 전송돼요"에 동의했는지


class Pull(BaseModel):
    name: str


def worker_error(r: requests.Response) -> str:
    try:
        d = r.json().get("detail")
    except (ValueError, AttributeError):
        d = None
    if r.status_code == 404:
        return "받아쓰기 프로그램이 예전 버전이에요. [설정] → [기본]에서 껐다가 다시 켜 주세요"
    return d["message"] if isinstance(d, dict) else str(d or f"워커 오류 {r.status_code}")


def tags(url: str, timeout: float = 4) -> list[dict]:
    """Ollama에 깔린 모델 [{name, size}]. 연결할 수 없으면 HTTPException"""
    try:
        r = requests.get(f"{url}/api/tags", timeout=(3, timeout), allow_redirects=False)
        r.raise_for_status()
        return sorted(({"name": str(m["name"]), "size": int(m.get("size") or 0)} for m in r.json()["models"]), key=lambda m: m["name"])
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Ollama에 연결하지 못했어요. 켜져 있는지, 주소가 맞는지 확인해 주세요")


def model_size(name: str) -> tuple[str, int]:
    """모델 이름으로 받을 크기를 ollama.com에 묻는다 (이름만 보낸다). (정리한 이름, 바이트)"""
    m = NAME.fullmatch(name.strip())
    if not m:
        raise HTTPException(400, "모델 이름은 gemma4:12b 처럼 적어 주세요 (ollama.com에 있는 모델만 받을 수 있어요)")
    space, base, tag = m[1] or "library", m[2], m[3] or "latest"
    try:
        r = requests.get(f"{REGISTRY}/v2/{space}/{base}/manifests/{tag}", timeout=(5, 15),
                         headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json"})
    except requests.RequestException:
        raise HTTPException(502, "ollama.com에 연결하지 못해 크기를 확인할 수 없어요")
    if r.status_code == 404:
        raise HTTPException(404, "그런 이름의 모델이 없어요. ollama.com에서 이름과 태그를 확인해 주세요")
    try:
        d = r.json()
        size = int((d.get("config") or {}).get("size") or 0) + sum(int(x["size"]) for x in d["layers"])
    except (ValueError, KeyError, TypeError, AttributeError):
        size = 0
    if not r.ok or size <= 0:
        raise HTTPException(502, "크기를 확인할 수 없어 받지 않았어요")
    return f"{m[1] + '/' if m[1] else ''}{base}:{tag}", size


def make_router(only_this_mac, worker_url: str, data_dir, stt_status, why_busy) -> APIRouter:
    """why_busy(name): worker·tunnel을 지금 끄면 안 되는 까닭 (꺼도 되면 None)"""
    api = APIRouter(prefix="/api/settings")

    def guard(request: Request) -> None:
        only_this_mac(request, LOCAL)

    def is_local(request: Request) -> bool:
        try:
            guard(request)
            return True
        except HTTPException:
            return False

    def worker(method: str, path: str, timeout: float, **kw) -> dict:
        try:
            r = requests.request(method, worker_url + path, headers=WORKER_HEAD, timeout=(3, timeout), **kw)
        except requests.ConnectionError:
            raise HTTPException(503, WORKER_OFF)
        except requests.RequestException:
            raise HTTPException(504, "추론 워커가 제때 답하지 않았어요")
        if not r.ok:
            raise HTTPException(502, worker_error(r))
        return r.json()

    @api.get("")
    def view(request: Request):
        """지금 쓰는 값. 다른 기기에서는 요약을 무엇으로 만드는지만 알려 준다"""
        eng, local = settings.summary_engine(), is_local(request)
        out = {"local": local, "summary": eng.public() if eng else None, "local_mac": settings.is_this_mac(settings.ollama_url())}
        if local:
            d = settings.load()
            out |= {"saved": bool(d), "ollama_url": settings.shown_url(), "connected": sorted(k for k, v in (d.get("connected") or {}).items() if v),
                    "consent": sorted(d.get("consent") or {}), "summary_model": settings.local_engine().model, "translate_model": settings.translate_model(),
                    "claude_model": d.get("claude_model") or "", "codex_model": d.get("codex_model") or "",
                    "company": {k: v["company"] for k, v in settings.CLI.items()}}
        return out

    @api.put("")
    def change(body: Change, request: Request):
        guard(request)
        d, new = settings.load(), {}
        if body.ollama_url is not None:
            try:
                url = settings.parse_url(body.ollama_url)
            except ValueError as e:
                raise HTTPException(400, str(e))
            if not settings.is_this_mac(url) and not body.ok:
                raise HTTPException(409, "이 맥 밖의 주소예요. 회의 글이 그 컴퓨터로 전송된다는 것을 확인해 주세요")
            new["ollama_url"] = url
        if body.summary_model or body.translate_model:
            have = {m["name"] for m in tags(settings.ollama_url())}
            for k in ("summary_model", "translate_model"):
                v = getattr(body, k)
                if v and v not in have:
                    raise HTTPException(400, "Ollama에 깔려 있지 않은 모델이에요")
                if v:
                    new[k] = v
        for k in settings.CLI:
            v = getattr(body, k + "_model")
            if v is not None:
                if v and v not in worker("GET", "/cli/status", 60)[k]["models"]:
                    raise HTTPException(400, "모르는 모델이에요")
                new[k + "_model"] = v or None
        if body.summary_backend is not None:
            if body.summary_backend not in ("ollama", *settings.CLI):
                raise HTTPException(400, "요약에 쓸 수 없는 방식이에요")
            if body.summary_backend in settings.CLI and not (d.get("connected") or {}).get(body.summary_backend):
                raise HTTPException(409, "먼저 'AI 연결'에서 연결해 주세요")
            new["summary_backend"] = body.summary_backend
        if new:
            settings.update(**new)
        return view(request)

    # ---------- 서버 상태, 켜고 끄기 (맥의 manager.py가 한다) ----------
    def manager(method: str, path: str) -> dict:
        try:
            r = requests.request(method, MANAGER_URL + path, timeout=(2, 6), headers={"X-VN-Key": (data_dir / "manager.key").read_text().strip()})
            d = r.json()
        except (OSError, ValueError):  # requests의 오류도 OSError다
            raise HTTPException(503, "관리 프로그램이 꺼져 있어요. 터미널의 voice-notes 폴더에서 ./vn.sh manager start 로 켜 주세요")
        if not r.ok:
            raise HTTPException(r.status_code if r.status_code == 409 else 502, str(d.get("error") or "켜고 끄지 못했어요"))
        return d

    @api.get("/server")
    def server_state(request: Request):
        guard(request)
        try:
            got = {"manager": True, **manager("GET", "/status")}
        except HTTPException:
            try:
                on = bool(requests.get(f"{worker_url}/health", timeout=2).json().get("ok"))
            except (requests.RequestException, ValueError):
                on = False
            got = {"manager": False, "worker": {"state": "on" if on else "off"}, "tunnel": {"state": "on" if auth.tunnel_url() else "off"}}
        try:
            ollama = {"ok": True, "models": len(tags(settings.ollama_url(), 2))}
        except HTTPException:
            ollama = {"ok": False}
        return {**got, "ollama": ollama, "password": auth.has_password(), "busy": {k: why_busy(k) for k in ("worker", "tunnel")}}

    @api.post("/server/{name}/{act}")
    def server_switch(name: str, act: str, request: Request):
        guard(request)
        if name not in ("worker", "tunnel") or act not in ("start", "stop"):
            raise HTTPException(404, "없는 명령이에요")
        if act == "stop" and (why := why_busy(name)):
            raise HTTPException(409, why)
        if name == "tunnel" and act == "start" and not auth.has_password():
            raise HTTPException(409, "비밀번호를 먼저 정해 주세요. 그 전에는 외부 주소를 켤 수 없어요")
        return manager("POST", f"/{name}/{act}")

    @api.post("/reset")
    def reset(request: Request):
        guard(request)
        settings.reset()
        return view(request)

    # ---------- Claude·Codex ----------
    @api.get("/ai")
    def ai(request: Request, fresh: bool = False):
        """이 맥에 깔린 claude·codex의 설치·로그인 여부와, .env로만 정하는 클라우드 번역의 상태 (키는 있는지만)"""
        guard(request)
        out = {"translate": {"backend": tr.BACKEND, "claude_key": bool(os.environ.get("ANTHROPIC_API_KEY")), "openai_key": bool(os.environ.get("OPENAI_API_KEY")),
                             "claude_model": tr.CLAUDE_MODEL, "openai_model": tr.OPENAI_MODEL}}
        try:
            return {**out, "cli": worker("GET", "/cli/status" + ("?fresh=1" if fresh else ""), 90)}
        except HTTPException as e:
            return {**out, "cli": None, "why": e.detail}

    def must_cli(name: str) -> None:
        if name not in settings.CLI:
            raise HTTPException(404, "모르는 프로그램이에요")

    @api.post("/ai/{name}")
    def connect(name: str, body: Connect, request: Request):
        guard(request)
        must_cli(name)
        d = settings.load()
        consent = d.get("consent") or {}
        if not consent.get(name) and not body.ok:
            raise HTTPException(409, "회의 글이 전송된다는 것을 먼저 확인해 주세요")
        st = worker("GET", "/cli/status?fresh=1", 90)[name]
        if not st["installed"] or not st["logged_in"]:
            raise HTTPException(409, f"{st['name']}가 깔려 있지 않아요" if not st["installed"] else f"터미널에서 {st['login_cmd']} 로 먼저 로그인해 주세요")
        settings.update(connected={**(d.get("connected") or {}), name: True},
                        consent={**consent, name: consent.get(name) or datetime.now(timezone.utc).isoformat(timespec="seconds")})
        return view(request)

    @api.delete("/ai/{name}")
    def disconnect(name: str, request: Request):
        """이 앱에서 쓰지 않는다. 프로그램의 로그인은 건드리지 않고, 요약에 쓰고 있었으면 이 맥의 모델로 돌린다"""
        guard(request)
        must_cli(name)
        d = settings.load()
        settings.update(connected={k: v for k, v in (d.get("connected") or {}).items() if k != name},
                        **({"summary_backend": "ollama"} if d.get("summary_backend") == name else {}))
        return view(request)

    @api.post("/ai/{name}/check")
    def check(name: str, request: Request):
        """짧은 인사 한마디를 보내 답이 오는지 본다 (회의 글은 보내지 않는다)"""
        guard(request)
        must_cli(name)
        got = worker("POST", "/cli/run", 100, json={"provider": name, "prompt": HELLO, "system": "한국어로 한 문장만 짧게 답해.", "timeout": 90,
                     "model": settings.load().get(name + "_model") or "", "job": "check-" + name + datetime.now().strftime("%H%M%S%f")})
        return {"ok": True, "model": got["model"], "sec": got["sec"]}

    # ---------- Ollama ----------
    def room(url: str) -> dict:
        """이 맥의 메모리와 남은 용량. 다른 컴퓨터의 Ollama면 알 수 없다"""
        if not settings.is_this_mac(url):
            return {"mem": None, "free": None}
        try:
            mem = worker("GET", "/host", 5)["mem"]
        except (HTTPException, KeyError):
            mem = None
        return {"mem": mem, "free": shutil.disk_usage(data_dir).free}  # data/는 이 맥의 폴더를 그대로 본다

    @api.get("/ollama")
    def ollama(request: Request):
        guard(request)
        url = settings.ollama_url()
        out = {"url": settings.shown_url(), "this_mac": settings.is_this_mac(url), **room(url)}
        try:
            return {**out, "ok": True, "models": tags(url)}
        except HTTPException as e:
            return {**out, "ok": False, "why": e.detail, "models": []}

    def look(name: str) -> dict:
        url = settings.ollama_url()
        full, size = model_size(name)
        r = room(url)
        # 도는 동안 모델 크기에 문맥 자리까지 1~2GB가 더 든다. 받아쓰기와 macOS가 쓸 몫을 남겨 절반을 넘으면 무겁다고 본다
        need = size * 1.1 + 1.5e9
        heavy = None if not r["mem"] else "too" if need > r["mem"] * 0.75 else "heavy" if need > r["mem"] * 0.5 else ""
        return {"name": full, "size": size, **r, "heavy": heavy, "full": r["free"] is not None and size + 5e9 > r["free"],
                "have": full in {m["name"] for m in tags(url)}, "this_mac": settings.is_this_mac(url)}

    @api.get("/ollama/size")
    def size(name: str, request: Request):
        guard(request)
        return look(name)

    def pulling(name: str, url: str, state: dict) -> None:
        parts: dict[str, tuple[int, int]] = {}
        try:
            with requests.post(f"{url}/api/pull", json={"model": name, "stream": True}, stream=True, timeout=(5, 300)) as r:
                r.raise_for_status()
                for ln in r.iter_lines():
                    if state["stop"].is_set():   # 연결을 끊으면 Ollama도 받기를 멈춘다. 받은 데까지는 남아 다음에 이어 받는다
                        state["state"] = "stopped"
                        return
                    if not ln:
                        continue
                    d = json.loads(ln)
                    if d.get("error"):
                        raise RuntimeError(str(d["error"])[:200])
                    state["status"] = str(d.get("status") or "")[:80]
                    if d.get("digest") and d.get("total"):
                        parts[d["digest"]] = (int(d.get("completed") or 0), int(d["total"]))
                        state["done"] = sum(a for a, _ in parts.values())
                        state["total"] = max(state["total"], sum(b for _, b in parts.values()))
                    if d.get("status") == "success":
                        state["state"] = "done"
            if state["state"] == "running":
                raise RuntimeError("끝까지 받지 못했어요")
        except (requests.RequestException, RuntimeError, ValueError) as e:
            state["state"], state["error"] = "stopped" if state["stop"].is_set() else "error", str(e)[:200]

    def shown() -> dict:
        return {k: v for k, v in PULL.items() if k != "stop"}

    @api.post("/ollama/pull")
    def pull(body: Pull, request: Request):
        guard(request)
        info = look(body.name)
        if info["full"]:
            raise HTTPException(409, "남은 용량이 모자라 받지 않았어요")
        with _pull_lock:
            if PULL.get("state") == "running":
                raise HTTPException(409, f"{PULL['name']}을(를) 받는 중이에요")
            PULL.clear()
            PULL.update(name=info["name"], status="", done=0, total=info["size"], state="running", error=None, stop=threading.Event())
            threading.Thread(target=pulling, args=(info["name"], settings.ollama_url(), PULL), daemon=True).start()
        return shown()

    @api.get("/ollama/pull")
    def pull_state(request: Request):
        guard(request)
        return shown()

    @api.delete("/ollama/pull")
    def pull_stop(request: Request):
        guard(request)
        if PULL.get("state") == "running":
            PULL["stop"].set()
        return shown()

    # ---------- 하는 일별 모델 ----------
    @api.get("/models")
    def roles(request: Request):
        """일마다 지금 쓰는 모델. 글은 화면(settings.js)이 쓰고 여기서는 코드가 실제로 고른 값만 준다"""
        guard(request)
        try:
            health = requests.get(f"{worker_url}/health", timeout=2).json()
        except (requests.RequestException, ValueError):
            health = None
        eng = settings.summary_engine()
        return {"worker": bool(health and health.get("ok")), "live": stt_status(["ko"], notes=True) if health else None,
                "whisper": (health or {}).get("model"), "speaker": (health or {}).get("diarization"),
                "translate": tr.BACKEND, "translate_model": settings.translate_model(), "summary": eng.public() if eng else None,
                "glossary_model": settings.local_engine().model if eng else None}

    return api
