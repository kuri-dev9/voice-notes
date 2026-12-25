"""이 앱의 문. 이 노트북에서 localhost로 직접 연 요청은 그냥 지나가고, 나머지(외부 URL, 휴대폰)는 비밀번호로 로그인해야 한다.

화면, API, WebSocket, 정적 파일을 모두 감싸는 ASGI 미들웨어라 새 경로를 만들어도 저절로 막힌다. 로그인 없이 열리는 것은 로그인 화면,
되는지만 답하는 /health, 아이콘 파일 두 개(ICONS)뿐이다. 이 노트북인지 확실하지 않으면 밖에서 온 것으로 본다.
data/auth.json: {"hash": 소금 친 scrypt, "sessions": {로그인 표의 sha256: 끝나는 시각}}. 비밀번호와 로그인 표 자체는 어디에도 남기지 않는다.
"""
import asyncio
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import segno
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from server.words import here

DATA = Path(os.environ.get("DATA_DIR", "/app/data"))
FILE, TUNNEL = DATA / "auth.json", DATA / "tunnel.json"   # tunnel.json은 vn.sh가 적는다
COOKIE, DAYS, MIN_LEN = "__Host-vn", 30, 8
LOCAL_HOST = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?", re.I)
RELAY = ("cf-", "x-forwarded", "x-real-ip", "forwarded", "cdn-loop", "via", "true-client-ip", "x-original")  # 터널·프록시가 붙이는 머리글
ICONS = ("/icon.svg", "/apple-touch-icon.png")   # 로그인 화면과 휴대폰 홈 화면에 나오는 아이콘. 회의 내용이 없는 이 두 파일만
_lock = threading.RLock()


# ---------- 누가 보냈나 ----------
def is_local(scope) -> bool:
    """이 노트북의 브라우저가 localhost로 직접 열었나. 포트는 127.0.0.1에만 열려 있고, 터널로 온 것은 주소나 머리글이 다르다"""
    h = Headers(scope=scope)
    hosts = h.getlist("host")
    if len(hosts) != 1 or not LOCAL_HOST.fullmatch(hosts[0]) or any(k.startswith(RELAY) for k in h.keys()):
        return False
    if h.get("sec-fetch-site") in ("cross-site", "same-site"):  # 다른 사이트가 시킨 요청. 링크를 눌러 온 것만 받는다
        return scope.get("method") == "GET" and h.get("sec-fetch-mode") == "navigate" and h.get("sec-fetch-dest") == "document"
    return True


def same_origin(scope) -> bool:
    """다른 사이트의 화면이 저장·지우기나 WebSocket을 몰래 부르지 못하게. Origin이 없으면 브라우저가 아니거나 보통의 읽기다"""
    h = Headers(scope=scope)
    origin = h.get("origin")
    if origin is None or (scope["type"] == "http" and scope["method"] in ("GET", "HEAD")):
        return True
    return urlsplit(origin).netloc.lower() == h.get("host", "").lower() != ""


# ---------- 비밀번호와 로그인 ----------
def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    # 깨진 파일이면 예외가 나서 바깥 요청은 모두 막힌다


def _save(d: dict) -> None:
    tmp = FILE.with_suffix(".json.tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(d), encoding="utf-8")
    tmp.replace(FILE)


def _scrypt(password: str, salt: bytes, n: int) -> bytes:
    # 휴대폰과 맥의 한글 입력이 다른 꼴로 와도 같은 비밀번호로
    return hashlib.scrypt(unicodedata.normalize("NFKC", password).encode(), salt=salt, n=n, r=8, p=1, maxmem=2 ** 27)


def has_password() -> bool:
    return bool(_load().get("hash"))


def set_password(password: str) -> None:
    """바꾸면 로그인해 둔 다른 기기는 모두 로그아웃된다"""
    salt, n = secrets.token_bytes(16), 2 ** 15
    with _lock:
        _save({"hash": f"scrypt${n}${salt.hex()}${_scrypt(password, salt, n).hex()}", "sessions": {}})


def check_password(password: str) -> bool:
    try:
        _, n, salt, want = _load()["hash"].split("$")
    except (KeyError, ValueError):
        return False
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), int(n)), bytes.fromhex(want))


def _key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(password: str) -> str | None:
    """맞으면 새 로그인 표. 확인하는 사이 비밀번호가 바뀌었으면 주지 않는다"""
    before = _load().get("hash")
    if not check_password(password):
        return None
    token, now = secrets.token_urlsafe(32), time.time()
    with _lock:
        d = _load()
        if d.get("hash") != before:
            return None
        live = sorted(((k, t) for k, t in d["sessions"].items() if t > now), key=lambda x: x[1])[-49:]
        d["sessions"] = {**dict(live), _key(token): int(now + DAYS * 86400)}
        _save(d)
    return token


def logged_in(scope) -> bool:
    cookies = Headers(scope=scope).getlist("cookie")
    token = next((m[1] for c in cookies if (m := re.search(rf"(?:^|;\s*){COOKIE}=([\w-]+)", c))), None)
    d = _load()
    return bool(token and d.get("hash") and d.get("sessions", {}).get(_key(token), 0) > time.time())


def logout(request: Request) -> None:
    with _lock:
        d = _load()
        if d.get("sessions", {}).pop(_key(request.cookies.get(COOKIE, "")), None):
            _save(d)


# ---------- 연달아 틀리면 잠깐 막기 (로그인 화면에만. 이 노트북과 이미 로그인한 기기는 상관없다) ----------
TRIES: dict[str, list[float]] = {}   # 주소 → [시도 수, 풀리는 시각, 마지막 시각]
RECENT: list[float] = []             # 모든 주소의 최근 1시간 시도
_hashing = asyncio.Lock()            # 느린 해시는 한 번에 하나만


def _who(scope) -> str:
    ip = Headers(scope=scope).get("cf-connecting-ip", "")[:60]
    try:
        a = ipaddress.ip_address(ip)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if a.version == 6 else ip
    except ValueError:
        return "?"


def wait_sec(who: str) -> int:
    """지금 시도해도 되면 0이고 한 번으로 센다 (확인하기 전에 세어, 한꺼번에 보내도 다섯 번까지만)"""
    now = time.time()
    RECENT[:] = [t for t in RECENT if now - t < 3600]
    for k in [k for k, v in TRIES.items() if now - v[2] > 3600]:
        TRIES.pop(k)
    t = TRIES.setdefault(who, [0, 0, now])
    if now < t[1]:
        return int(t[1] - now) + 1
    if len(RECENT) >= 300:
        return 600
    RECENT.append(now)
    t[0], t[2] = t[0] + 1, now
    if t[0] >= 5:
        t[1] = now + min(900, 60 * 2 ** (t[0] - 5))
    return 0


def _page(title: str, body: str, status: int, **headers) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<link rel="icon" type="image/svg+xml" href="/icon.svg"><link rel="apple-touch-icon" href="/apple-touch-icon.png"><title>음성 노트</title><style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f5f7;color:#1d1d1f;font:16px/1.6 system-ui,-apple-system,"Apple SD Gothic Neo",sans-serif;word-break:keep-all}}
main{{width:min(360px,calc(100vw - 32px));background:#fff;border:1px solid #e0e0e0;border-radius:18px;padding:24px;box-sizing:border-box}}img{{display:block;margin:0 0 8px -5px}}h1{{font-size:20px;margin:0 0 12px}}p{{margin:8px 0}}
input,button{{width:100%;box-sizing:border-box;font:inherit;padding:12px;border-radius:11px;border:1px solid #d0d0d5;margin-top:8px}}button{{background:#06c;border-color:#06c;color:#fff;font-weight:600;border-radius:99px}}.e{{color:#c92a2a}}</style></head>
<body><main><img src="/icon.svg" width="56" height="56" alt=""><h1>{title}</h1>{body}</main></body></html>""", status, headers={
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'", **headers})


def login_page(error: str = "", status: int = 401, back: bool = False) -> HTMLResponse:
    return _page("음성 노트", f"""<form method="post" action="/login{'?back=1' if back else ''}"><label>비밀번호<input type="password" name="password" autocomplete="current-password" maxlength="200" required autofocus></label>
{f'<p class="e" role="alert">{html.escape(error)}</p>' if error else ''}<button>열기</button></form>""", status)


async def _login(request: Request) -> Response:
    back = request.query_params.get("back") == "1"
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > 4000:
            return login_page("비밀번호가 맞지 않아요.", 400, back)
    wait = wait_sec(who := _who(request.scope))
    if wait:
        return login_page(f"여러 번 틀려서 잠깐 막았어요. {wait if wait < 60 else wait // 60}{'초' if wait < 60 else '분'}쯤 뒤에 다시 해 주세요.", 429, back)
    password = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0]
    async with _hashing:
        token = await asyncio.to_thread(login, password[:200])
    if not token:
        return login_page("비밀번호가 맞지 않아요.", 401, back)
    TRIES.pop(who, None)
    res = _page("로그인됐어요", "<p>이 탭을 닫고 보던 화면으로 돌아가 주세요.</p>", 200) if back else RedirectResponse("/", 303)
    res.set_cookie(COOKIE, token, max_age=DAYS * 86400, path="/", secure=True, httponly=True, samesite="lax")
    return res


async def _outside(request: Request) -> Response | None:
    """밖에서 온 요청. 로그인했으면 None (그대로 지나간다), 아니면 대신 보낼 답"""
    path, method = request.url.path, request.method
    # 파일을 고르는 데 쓰는 scope의 경로로만 본다: request.url은 Host 머리글을 섞어 만들어서 다른 경로를 아이콘처럼 꾸밀 수 있다
    if request.scope["path"] in ICONS and method in ("GET", "HEAD"):
        return None
    ok = logged_in(request.scope)
    if path == "/health" and not ok:
        return JSONResponse({"ok": True})
    page = method in ("GET", "HEAD") and "text/html" in request.headers.get("accept", "")
    if not has_password():
        why = here("아직 열 수 없어요. 노트북의 [설정] → [휴대폰]에서 비밀번호를 먼저 정해 주세요.")
        return _page("음성 노트", f"<p>{why}</p>", 403) if page else JSONResponse({"detail": why}, 403)
    if path == "/login":
        if method == "POST":
            return await _login(request)
        return RedirectResponse("/", 303) if ok else login_page(status=200, back=request.query_params.get("back") == "1")
    if not ok:
        return login_page() if page else JSONResponse({"detail": "로그인이 풀렸어요. 다시 로그인해 주세요."}, 401)
    if path == "/logout" and method == "POST":
        logout(request)
        res = JSONResponse({"ok": True})
        res.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return res
    return None


class Gate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        ws, local = scope["type"] == "websocket", is_local(scope)
        if ws:
            if not same_origin(scope) or not (local or logged_in(scope)):
                return await send({"type": "websocket.close", "code": 4401})  # 받기 전에 닫으면 403이 된다
            return await self.app(scope, receive, send)
        if not same_origin(scope):
            return await JSONResponse({"detail": "다른 사이트에서 온 요청이에요"}, 403)(scope, receive, send)
        if local:
            return await self.app(scope, receive, send)

        async def private(msg):  # 터널 회사나 휴대폰 브라우저에 회의 글이 남지 않게
            if msg["type"] == "http.response.start":
                h = MutableHeaders(scope=msg)
                h["Cache-Control"], h["X-Frame-Options"], h["Referrer-Policy"] = "private, no-store", "DENY", "same-origin"
            await send(msg)
        res = await _outside(Request(scope, receive))
        await (res or self.app)(scope, receive, private)


# ---------- 설정 화면의 "휴대폰에서 열기" (이 노트북에서만) ----------
class NewPassword(BaseModel):
    password: str = ""


def tunnel_url() -> str | None:
    """vn.sh가 적어 둔 외부 주소"""
    try:
        url = str(json.loads(TUNNEL.read_text(encoding="utf-8"))["url"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return url if re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", url) else None


def tunnel() -> dict:
    """외부 주소와, 그 주소가 열리는 것을 vn.sh가 확인했는지. 여기서 직접 찾아보지 않는다: 새 주소를 일찍 찾으면
    "없는 주소"라는 답이 남아 더 오래 안 열린다. 90초가 지나도 안 열리면 QR은 보여 준다"""
    url = tunnel_url()
    if not url:
        return {"state": "off"}
    try:
        d = json.loads(TUNNEL.read_text(encoding="utf-8"))
        on, sec = d.get("open") is True, max(0, int(time.time() - d.get("at", 0)))
    except (OSError, ValueError, TypeError, AttributeError):
        on, sec = False, 0
    out = {"state": "on" if on else "wait", "url": url, "seconds": sec}
    return {**out, "qr": segno.make(url, error="m").svg_inline(scale=5, border=3)} if on or sec >= 90 else out


def make_router(only_this_mac) -> APIRouter:
    api, what = APIRouter(prefix="/api/remote"), here("이 설정은 이 노트북에서 localhost 주소로 열었을 때만 볼 수 있어요")

    @api.get("")
    def view(request: Request):
        only_this_mac(request, what)
        d = _load()
        return {"password": bool(d.get("hash")), "devices": sum(t > time.time() for t in d.get("sessions", {}).values()), "tunnel": tunnel()}

    @api.put("/password")
    def change(body: NewPassword, request: Request):
        only_this_mac(request, what)
        if not MIN_LEN <= len(body.password) <= 200:
            raise HTTPException(400, f"비밀번호는 {MIN_LEN}자 이상으로 정해 주세요")
        set_password(body.password)
        return {"ok": True}

    return api
