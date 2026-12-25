"""설정 화면의 API. 바꾸기·연결·모델 받기는 이 노트북의 localhost에서만 (부르는 쪽이 only_this_mac을 준다)"""
import json
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from typing import Literal

import requests
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from server import auth, power, settings
from server import translate as tr
from server.words import WINDOWS, here

LOCAL = here("설정은 이 노트북에서 localhost 주소로 열었을 때만 바꿀 수 있어요")
WORKER_HEAD = {"X-Voice-Notes": "1"}
REGISTRY = os.environ.get("OLLAMA_REGISTRY", "https://registry.ollama.ai").rstrip("/")
NAME = re.compile(r"(?:([a-z0-9][\w.-]{0,60})/)?([a-z0-9][\w.-]{0,80})(?::([\w.-]{1,80}))?", re.I)
HELLO = "안녕"
PULL: dict = {}   # 받는 중인 모델 하나 {name, status, done, total, state: running|done|stopped|error, error}
_pull_lock = threading.Lock()


class Pick(BaseModel):
    backend: str
    model: str = ""


class Change(BaseModel):
    summary_order: list[Pick] | None = None  # 요약에 쓸 AI의 순위 (통째로 바꾼다)
    agree: list[str] = []     # "회의 글이 전송돼요"에 답한 것 (순위에 새로 넣거나 1순위로 올린 방식)
    summary_backend: str | None = None       # 순위가 생기기 전 화면이 보낸다
    translate_model: str | None = None
    notes_stt: Literal["apple", "whisper"] | None = None      # 녹음 중 받아쓰기에서 먼저 쓸 것
    translate_stt: Literal["apple", "whisper"] | None = None  # 실시간 번역의 받아쓰기에서 먼저 쓸 것
    ollama_url: str | None = None
    worker_auto: bool | None = None  # 받아쓰기 프로그램을 쓸 때만 켜기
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


def make_router(only_this_mac, data_dir, stt_status, why_busy) -> APIRouter:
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
        """꺼져 있으면 켜서 묻는다 (연결·확인처럼 사용자가 누른 일에만 쓴다. 보기만 할 때는 power.info)"""
        try:
            with power.use(timeout=90):
                r = requests.request(method, power.WORKER_URL + path, headers=WORKER_HEAD, timeout=(3, timeout), **kw)
        except power.Failed as e:
            raise HTTPException(e.code, str(e))
        except requests.ConnectionError:
            raise HTTPException(503, "받아쓰기 프로그램이 답하지 않았어요. 다시 눌러 주세요")
        except requests.RequestException:
            raise HTTPException(504, "추론 워커가 제때 답하지 않았어요")
        if not r.ok:
            raise HTTPException(502, worker_error(r))
        return r.json()

    def cli_status(fresh: bool) -> dict | None:
        """claude·codex의 설치·로그인과 모델 이름. fresh가 아니면 켜져 있을 때만 묻고, 꺼져 있으면 지난번에 안 값"""
        if not fresh:
            return power.info("cli", "/cli/status", 90)
        got = worker("GET", "/cli/status?fresh=1", 90)
        power.keep("cli", got)
        return got

    @api.get("")
    def view(request: Request):
        """지금 쓰는 값. 다른 기기에서는 요약을 무엇으로 만드는지만 알려 준다"""
        order, local = [e.public() for e in settings.engines()], is_local(request)
        out = {"local": local, "summary": order[0] if order else None, "order": order, "local_mac": settings.is_this_mac(settings.ollama_url())}
        if local:
            d = settings.load()
            out |= {"saved": bool(d), "ollama_url": settings.shown_url(), "connected": sorted(k for k, v in (d.get("connected") or {}).items() if v),
                    "consent": sorted(d.get("consent") or {}), "translate_model": settings.translate_model(), "order_max": settings.ORDER_MAX,
                    "company": {k: v["company"] for k, v in settings.CLI.items()}}
        return out

    def check_order(order: list[dict], agree: list[str]) -> list[dict]:
        """새 순위가 쓸 수 있는 것인지 보고, 회의 글이 새로 나가게 되는 곳마다 알림에 답했는지 확인한다"""
        now, linked = settings.summary_order(), settings.load().get("connected") or {}
        if not 1 <= len(order) <= settings.ORDER_MAX:
            raise HTTPException(400, f"요약에 쓸 AI는 하나에서 {settings.ORDER_MAX}개까지 고를 수 있어요")
        if any(x in order[:i] for i, x in enumerate(order)):
            raise HTTPException(400, "이미 순위에 있는 AI예요")
        fresh = [x for x in order if x not in now]  # 그대로 둔 것은 다시 묻지 않는다 (Ollama가 꺼져 있어도 순서는 바꿀 수 있게)
        have = {m["name"] for m in tags(settings.ollama_url())} if any(x["backend"] == "ollama" for x in fresh) else set()
        for x in fresh:
            b, m = x["backend"], x["model"]
            if b == "ollama" and m not in have:
                raise HTTPException(400, "Ollama에 깔려 있지 않은 모델이에요")
            if b in settings.CLI and not linked.get(b):
                raise HTTPException(409, "먼저 아래에서 연결해 주세요")
            if b in settings.CLI and m and m not in (cli_status(False) or cli_status(True))[b]["models"]:
                raise HTTPException(400, "모르는 모델이에요")
            if b not in ("ollama", *settings.CLI):
                raise HTTPException(400, "요약에 쓸 수 없는 방식이에요")
        away = lambda b: b != "ollama" or not settings.is_this_mac(settings.ollama_url())
        had, first = {x["backend"] for x in now}, now[0]["backend"] if now else None
        for i, b in enumerate(x["backend"] for x in order):
            if away(b) and (b not in had or (i == 0 and b != first)) and b not in agree:
                raise HTTPException(409, "회의 글이 전송된다는 것을 먼저 확인해 주세요")
        return order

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
                raise HTTPException(409, here("이 맥 밖의 주소예요. 회의 글이 그 컴퓨터로 전송된다는 것을 확인해 주세요"))
            new["ollama_url"] = url
        if body.translate_model:
            if body.translate_model not in {m["name"] for m in tags(settings.ollama_url())}:
                raise HTTPException(400, "Ollama에 깔려 있지 않은 모델이에요")
            new["translate_model"] = body.translate_model
        if body.summary_backend is not None:
            raise HTTPException(409, "화면이 예전 버전이에요. 새로고침한 뒤 'AI 연결'에서 골라 주세요")
        if body.summary_order is not None:
            settings.save_order(check_order([{"backend": x.backend, "model": x.model} for x in body.summary_order], body.agree))
        new |= {k: v for k in ("notes_stt", "translate_stt") if (v := getattr(body, k))}
        if body.worker_auto is not None:
            new["worker_auto"] = None if body.worker_auto else False  # 기본은 켜짐
        if new:
            settings.update(**new)
        return view(request)

    # ---------- 서버 상태, 켜고 끄기 (맥의 manager.py가 한다) ----------
    @api.get("/server")
    def server_state(request: Request):
        guard(request)
        try:
            got = {"manager": True, **power.manager("GET", "/status")}
        except power.Failed:
            got = {"manager": False, "worker": {"state": power.look()["state"]}, "tunnel": {"state": "on" if auth.tunnel_url() else "off"}}
        try:
            ollama = {"ok": True, "models": len(tags(settings.ollama_url(), 2))}
        except HTTPException:
            ollama = {"ok": False}
        return {**got, "auto": power.auto(), "ollama": ollama, "password": auth.has_password(), "busy": {k: why_busy(k) for k in ("worker", "tunnel")}}

    @api.post("/server/{name}/{act}")
    def server_switch(name: str, act: str, request: Request):
        guard(request)
        if name not in ("worker", "tunnel") or act not in ("start", "stop"):
            raise HTTPException(404, "없는 명령이에요")
        if name == "tunnel" and act == "start" and not auth.has_password():
            raise HTTPException(409, "비밀번호를 먼저 정해 주세요. 그 전에는 외부 주소를 켤 수 없어요")
        try:
            if name == "worker" and act == "stop":
                return power.stop_worker(lambda: why_busy("worker"))
            if act == "stop" and (why := why_busy(name)):
                raise HTTPException(409, why)
            return power.manager("POST", f"/{name}/{act}")
        except power.Failed as e:
            raise HTTPException(e.code, str(e))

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
            got = cli_status(fresh)
        except HTTPException as e:
            return {**out, "cli": None, "why": e.detail}
        return {**out, "cli": got, **({} if got else {"why": "아직 확인한 적이 없어요. 아래 [설치·로그인 다시 확인]을 눌러 주세요."})}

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
        st = cli_status(True)[name]
        if not st["installed"] or not st["logged_in"]:
            raise HTTPException(409, f"{st['name']}가 깔려 있지 않아요" if not st["installed"] else f"터미널에서 {st['login_cmd']} 로 먼저 로그인해 주세요")
        before = settings.summary_order()
        settings.update(connected={**(d.get("connected") or {}), name: True},
                        consent={**consent, name: consent.get(name) or datetime.now(timezone.utc).isoformat(timespec="seconds")})
        if before and settings.summary_order() != before:  # 연결만으로는 순위에 들어가지 않는다 (예전에 고른 값이 남아 있어도)
            settings.save_order(before)
        return view(request)

    @api.delete("/ai/{name}")
    def disconnect(name: str, request: Request):
        """이 앱에서 쓰지 않는다. 프로그램의 로그인은 건드리지 않고, 요약 순위에서도 뺀다 (남는 것이 없으면 Ollama로)"""
        guard(request)
        must_cli(name)
        d = settings.load()
        linked = {k: v for k, v in (d.get("connected") or {}).items() if k != name}
        now = settings.summary_order()
        if any(x["backend"] == name for x in now):
            settings.save_order([x for x in now if x["backend"] != name] or [{"backend": "ollama", "model": settings.local_engine().model}], connected=linked)
        else:  # 순위에 없었다. 예전 설정에 남은 것이 다시 연결할 때 저절로 살아나지 않게 지운다
            settings.update(connected=linked, **({"summary_backend": "ollama"} if d.get("summary_backend") == name else {}))
        return view(request)

    @api.post("/ai/{name}/check")
    def check(name: str, request: Request):
        """짧은 인사 한마디를 보내 답이 오는지 본다 (회의 글은 보내지 않는다)"""
        guard(request)
        must_cli(name)
        got = worker("POST", "/cli/run", 100, json={"provider": name, "prompt": HELLO, "system": "한국어로 한 문장만 짧게 답해.", "timeout": 90,
                     "model": next((x["model"] for x in settings.summary_order() if x["backend"] == name), ""), "job": "check-" + name + datetime.now().strftime("%H%M%S%f")})
        return {"ok": True, "model": got["model"], "sec": got["sec"]}

    # ---------- Ollama ----------
    def room(url: str) -> dict:
        """이 맥의 메모리와 남은 용량. 다른 컴퓨터의 Ollama면 알 수 없다"""
        if not settings.is_this_mac(url):
            return {"mem": None, "free": None}
        return {"mem": (power.info("host", "/host", 5) or {}).get("mem"), "free": shutil.disk_usage(data_dir).free}  # data/는 이 맥의 폴더를 그대로 본다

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
        health = power.info("health", "/health", 2)  # 꺼져 있으면 지난번 값 (모델 이름만 쓴다)
        order = [e.public() for e in settings.engines()]
        return {"stt": {"notes": [stt_status(["ko"], notes=True)],
                        "translate": [{"langs": f"한국어·{n}", **stt_status(["ko", x])} for x, n in (("en", "영어"), ("ja", "일본어"))]},
                "whisper": power.whisper_name() if WINDOWS else (health or {}).get("model"), "speaker": (health or {}).get("diarization"),
                "draft": (health or {}).get("draft_mt") or {"name": None if WINDOWS else "apple", "note": None},
                "translate": tr.BACKEND, "translate_model": settings.translate_model(), "summary": order,
                "glossary_model": settings.local_engine().model if order else None}

    return api
