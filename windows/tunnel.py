"""외부 주소(cloudflared 임시 터널)를 켜고 지켜본다. 규칙은 vn.sh와 같다.

- 비밀번호를 정하기 전에는 켜지 않는다.
- 새 주소는 처음 열릴 때까지 GRACE_SEC 동안 기다린다. 잠깐 흔들린 것으로 바꾸지 않게 두 번 이어서 답이 없을 때만 새로 띄운다.
- 휴대폰으로 녹음 중이거나 끊긴 그 녹음을 서버가 기다리는 동안에는 바꾸지 않는다.
- 새로 띄우지 못하면(인터넷 끊김, Cloudflare 429 등) 60초부터 최대 10분까지 늘려 가며 다시 한다.
"""
import http.client
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.request

import psutil

from windows import common as c

WATCH_SEC = float(os.environ.get("VN_WATCH_SEC", "30"))   # 확인 간격(초). 시험할 때만 줄인다
GRACE_SEC = float(os.environ.get("VN_GRACE_SEC", "180"))  # 새 주소가 퍼지기를 기다리는 시간(초)
URL = re.compile(r"https://[a-zA-Z0-9.-]*\.trycloudflare\.com")
HERE = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 이 PC 안의 주소는 프록시를 거치지 않는다


class Failed(RuntimeError):
    pass


def log_text() -> str:
    try:
        return c.log_file("tunnel").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def url() -> str:
    # 오류 글에 나오는 api.trycloudflare.com은 접속 주소가 아니다
    return next((u for u in URL.findall(log_text()) if u != "https://api.trycloudflare.com"), "")


def age() -> float:
    p = c.process("tunnel")
    return max(0.0, time.time() - p.create_time()) if p else 0.0


def may() -> bool:
    return bool(c.read_json(c.AUTH).get("hash"))


def seen_open() -> bool:
    d = c.read_json(c.TUNNEL)
    return d.get("open") is True and d.get("url") == url() != ""


def write(opened: bool) -> None:
    c.write_json(c.TUNNEL, {"url": url(), "at": int(time.time() - age()), "open": opened})


def save() -> None:
    """설정 화면과 트레이 앱이 읽을 파일을 지금에 맞춘다"""
    now = url() if c.alive("tunnel") else ""
    if not now:
        c.TUNNEL.unlink(missing_ok=True)
    elif c.read_json(c.TUNNEL).get("url") != now:
        write(False)


def end_leftover() -> None:
    """pid 파일이 없어져 놓친 것이 외부 주소를 열어 두지 않게. 이 포트를 여는 것만 끝낸다"""
    for p in psutil.process_iter():
        try:
            if p.name().lower().startswith("cloudflared") and c.looks_like("tunnel", p.cmdline()):
                c.kill_tree(p)
        except (psutil.Error, IndexError):
            pass


def start() -> str:
    if not may():
        raise Failed(f"터널을 켜지 않았어요: 아직 비밀번호가 없어요. http://localhost:{c.PORT} 의 [설정] → [휴대폰]에서 먼저 정해 주세요.")
    end_leftover()
    exe = c.TOOLS / ("cloudflared.exe" if c.WIN else "cloudflared")
    try:
        p = c.spawn([str(exe) if exe.exists() else "cloudflared", "tunnel", "--url", f"http://127.0.0.1:{c.PORT}"], c.log_file("tunnel"), c.base_env(), fresh=True)
    except OSError as e:
        raise Failed(f"cloudflared를 켜지 못했어요: {e}")
    try:
        c.keep_pid("tunnel", p.pid)
    except psutil.Error:
        pass  # 바로 끝났다
    for _ in range(60):
        if now := url():
            save()
            return now
        if p.poll() is not None:
            break
        time.sleep(0.5)
    said = log_text()
    stop()
    if "status 429" in said or "429 Too Many" in said:
        raise Failed("터널을 못 띄웠어요: Cloudflare가 임시 터널 만들기를 잠시 막았어요(429). 저절로 다시 시도해요. 보통 10분쯤 지나면 풀려요.")
    raise Failed(f"터널 주소를 못 받았어요. 인터넷을 확인해 주세요 (기록: {c.log_file('tunnel')})")


def stop() -> None:
    c.end("tunnel")
    end_leftover()
    c.TUNNEL.unlink(missing_ok=True)


# ---------- 정말 열리나 ----------
def _ask_cloudflare(host: str) -> tuple[bool, str]:
    """(이름 서버가 답했나, IP). 새 주소를 너무 일찍 보통 방법으로 찾으면 "없는 주소"라는 답이 PC나 공유기에 남아 더 오래 안 열린다.
    그래서 답을 기억해 두지 않는 Cloudflare 원래 이름 서버에 바로 묻는다"""
    import dns.exception
    import dns.message
    import dns.query
    import dns.rdatatype
    import dns.resolver
    try:
        servers = [str(x.target) for x in dns.resolver.resolve("trycloudflare.com", "NS", lifetime=3)][:2]
    except (dns.exception.DNSException, OSError):
        return False, ""
    for ns in servers:
        try:
            r = dns.query.udp(dns.message.make_query(host, "A"), socket.gethostbyname(ns), timeout=2)
        except (dns.exception.DNSException, OSError):
            continue
        return True, next((x.address for a in r.answer if a.rdtype == dns.rdatatype.A for x in a), "")
    return False, ""


def _status(host: str, ip: str) -> int:
    class To(http.client.HTTPSConnection):
        def connect(self):
            self.sock = ssl.create_default_context().wrap_socket(socket.create_connection((ip, 443), 10), server_hostname=host)
    con = To(host, timeout=10)
    try:
        con.request("GET", "/health")
        return con.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        con.close()


def is_open() -> bool:
    now = url()
    if not now or not c.alive("tunnel"):
        return False
    host = now.removeprefix("https://")
    answered, ip = _ask_cloudflare(host)
    if ip:
        code = _status(host, ip)
    elif answered or age() < 90:
        return False
    else:  # 이름 서버에 바로 물을 수 없는 네트워크: 넉넉히 지난 뒤에만 보통 방법으로
        try:
            with urllib.request.urlopen(now + "/health", timeout=10) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except (OSError, http.client.HTTPException):
            code = 0
    if code in (0, 530):  # 530: 주소는 있는데 이어진 터널이 없다
        return False
    if not seen_open():
        write(True)
    return True


def is_new(grace: float = GRACE_SEC) -> bool:
    return c.alive("tunnel") and not seen_open() and age() < grace


def get(path: str):
    with HERE.open(f"http://127.0.0.1:{c.PORT}{path}", timeout=5) as r:
        return json.load(r)


def web_up() -> bool:
    try:
        return bool(get("/health").get("ok"))
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False


def phone_recording() -> bool:
    """휴대폰으로 녹음 중이거나 끊긴 그 녹음을 기다리나. 알 수 없으면 그렇다고 본다"""
    try:
        now = [get("/api/stream/" + r["id"]) for r in get("/api/recordings") if r.get("status") == "recording"]
        return any(s.get("alive") and s.get("remote") is not False for s in now)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return True


def ensure() -> None:
    """떠 있으면 그대로 두고(주소 유지), 꺼졌거나 죽었으면 새로 띄운다"""
    if c.alive("tunnel") and not is_open() and not is_new() and not phone_recording():
        print("터널 주소가 죽어 있어요. 새로 띄웁니다. 주소가 바뀌어요.")
        stop()
    if not c.alive("tunnel"):
        start()
    save()


# ---------- 감시 ----------
def watch(ended) -> None:
    def say(text: str) -> None:
        print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)
    fails, wait, backoff, grace, held = 0, 1.0, 60.0, GRACE_SEC, False
    short = max(1.0, WATCH_SEC / 3)
    say("감시 시작")
    while not ended.wait(wait):
        if not web_up():
            fails, wait = 0, WATCH_SEC
            continue
        if is_open():
            fails, wait, backoff, grace, held = 0, WATCH_SEC, 60.0, GRACE_SEC, False
            continue
        if is_new(grace):
            wait = min(short, 5.0)
            continue
        fails, wait = fails + 1, short
        if fails < 2:
            continue
        if phone_recording():
            if not held:
                say("주소가 응답하지 않지만 휴대폰 녹음이 끝날 때까지 바꾸지 않음")
            held = True
            continue
        if ended.is_set():
            break
        say("터널 주소 응답 없음 -> 새로 띄움")
        held = False
        if not seen_open():
            grace = min(600.0, grace * 2)
        stop()
        try:
            start()
            say("새 주소를 받음")
            fails, backoff, wait = 0, 60.0, short
        except Failed as e:
            say(f"{e} {int(backoff)}초 뒤 다시")
            wait, backoff = backoff, min(600.0, backoff * 2)
