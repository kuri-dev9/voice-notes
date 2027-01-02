"""에뮬레이터의 앱과 이 저장소의 진짜 서버 코드를 붙여 본다. 받아쓰기·번역은 가짜(bench/scripts/fake_server.py)라 모델과 외부 서비스를 쓰지 않는다.
사용법: python android/ci/run.py <1|2|3|4> <ci.apk> <release.apk> <결과 폴더>   (cert.pem, key.pem은 결과 폴더의 옆 tls/에)
앱은 https만 받으므로 시험용 인증서를 쓴다. 그 인증서는 ci용 앱만 믿고, 올리는 release 앱은 거절하는지도 본다.
"""
import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bench/scripts"))
import uvicorn  # noqa: E402
from fastapi import WebSocket, WebSocketDisconnect  # noqa: E402
from fake_server import A, port  # noqa: E402

PART, CI_APK, REL_APK, OUT = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
OUT.mkdir(parents=True, exist_ok=True)
P, PW, ORIGIN = "app.voicenotes.phone", secrets.token_hex(6), "https://10.0.2.2:9443"
bad, tokens = [], []


def ok(name, cond, extra=""):
    print("통과" if cond else "실패", name, "" if cond else extra, flush=True)
    if not cond:
        bad.append(name)
        shot("fail-" + re.sub(r"\W+", "_", name)[:30])


# ---------- 서버와 끊을 수 있는 길 ----------
A.auth.set_password(PW)
_login = A.auth.login
A.auth.login = lambda p: (lambda t: (t and tokens.append(t), t)[1])(_login(p))
# 로그인한 앱이 보낸 기기 정보 (User-Agent, X-VN-Name)와 마지막으로 온 때
said, _in = {}, A.auth.logged_in
def logged_in(scope):
    if yes := _in(scope):
        h = dict(scope["headers"]); said.update(ua=h.get(b"user-agent", b"").decode(), name=unquote(h.get(b"x-vn-name", b"").decode()), at=time.time(), n=said.get("n", 0) + 1)
        if scope["path"] == "/ws/stream": said["stream"] = scope["query_string"].decode()
    return yes
A.auth.logged_in = logged_in
A.convert_upload = lambda rec_id, orig: A.patch_meta(rec_id, status="recorded", duration=1.0)

def fake_summary(rec_id, what="both", tz=-540, job=None):
    time.sleep(10)
    doc = lambda t: {"title": "", "lead": t, "sections": [{"name": "", "type": "list", "items": [{"text": "x"}]}]}
    A.write_summaries(rec_id, {"brief": {"doc": doc("가짜 간략이에요")}, "detail": {"doc": doc("가짜 상세예요")}})
    A.end_job(rec_id, job)
    A.patch_meta(rec_id, status="done", summary_run=None)


A.resummarize = fake_summary
A.STT_LANGS = (*A.STT_LANGS, ["ko", "en"])     # 노트북의 새 서버는 한국어가 든 묶음이면 무엇이든 받는다. 이 브랜치의 서버는 옛 묶음만 안다


# 다른 기기의 녹음을 함께 보는 길 (/api/live, /ws/watch). 이 브랜치의 서버에는 아직 없어, 노트북의 새 서버(server/watch.py)와 같은 꼴의 말을 여기서 낸다
class Air:
    item, log, joined, full, calm = None, [], 0, False, None      # item이 None이면 이 길이 없는 옛 노트북처럼 404
    now = {"mode": "translate", "langs": ["ko", "en"], "missing": [], "notes": False, "record_only": False, "connected": True, "remote": True, "finishing": False,
           "activity": "", "quiet": False, "engine": "apple", "engine_note": ""}


def air_list():
    from fastapi.responses import JSONResponse
    return JSONResponse([{**Air.item, **Air.now}] if Air.item else {"detail": "Not Found"}, 200 if Air.item else 404)


async def air_watch(ws: WebSocket):
    await ws.accept(); Air.joined += 1; Air.calm = ws.query_params.get("calm")
    if Air.full or not Air.item or ws.path_params["rec_id"] != Air.item["id"]:
        await ws.send_json({"type": "full", "max": 5} if Air.full else {"type": "gone"}); return await ws.close()
    i = len(Air.log); await ws.send_json({**Air.hello(), **Air.now, "type": "hello", **Air.item})
    try:
        while True:
            while i < len(Air.log):
                await ws.send_json(Air.log[i]); i += 1
                if Air.log[i - 1]["type"] == "final": return await ws.close()
            await asyncio.sleep(.1)
    except (WebSocketDisconnect, RuntimeError):
        pass


A.app.add_api_route("/api/live", air_list); A.app.add_api_websocket_route("/ws/watch/{rec_id}", air_watch)
# 찾기와 중요 표시도 노트북의 새 서버(server/find.py)에만 있다
def seek(q: str): said["q"] = q; return [{"id": m["id"], "where": "line", "at": (A._lines_of(m["id"]) or [{"start": 0}])[0]["start"], "text": "찾은 말이에요"} for m in A.read_meta() if q.lower() in (m.get("title") or "").lower()]
def put_marks(rec_id: str, body: dict): A.patch_meta(rec_id, marks=body["at"]); return {"marks": body["at"]}
_receive = WebSocket.receive
async def receive(ws):
    m = await _receive(ws)
    if '"marks"' in (m.get("text") or ""): said["marks"] = json.loads(m["text"])["at"]
    return m
WebSocket.receive = receive
A.app.add_api_route("/api/search", seek); A.app.add_api_route("/api/recordings/{rec_id}/marks", put_marks, methods=["PUT"])
A.app.router.routes[:0] = [A.app.router.routes.pop() for _ in range(4)]     # 화면 파일을 주는 길보다 앞에
TP = port()
threading.Thread(target=uvicorn.Server(uvicorn.Config(A.app, host="127.0.0.1", port=TP, log_level="error", ssl_certfile="tls/cert.pem", ssl_keyfile="tls/key.pem")).run, daemon=True).start()


class Road:
    """에뮬레이터 → 서버. cut: 끊고 받지 않는다. hold: 지금 연결의 소리를 붙들어 두었다가 나중에 흘려보낸다 (터널에 밀린 소리 흉내)"""
    def __init__(self):
        self.up, self.pairs, self.held = True, set(), None
        self.s = socket.create_server(("0.0.0.0", 9443))
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            c, _ = self.s.accept()
            if not self.up:
                c.close()
                continue
            u = socket.create_connection(("127.0.0.1", TP))
            self.pairs.add((c, u))
            for a, b, out in ((c, u, True), (u, c, False)):
                threading.Thread(target=self.pump, args=(a, b, out, (c, u)), daemon=True).start()

    def pump(self, a, b, out, pair):
        try:
            while d := a.recv(65536):
                if out and self.held is not None and pair in self.held:
                    self.held[pair].append(d)
                    continue
                b.sendall(d)
        except OSError:
            pass
        if self.held is not None and pair in self.held:
            return          # 붙들어 둔 연결은 서버 쪽을 열어 둔다
        for x in pair:
            try:
                x.shutdown(2)
            except OSError:
                pass
        self.pairs.discard(pair)

    def cut(self):
        self.up = False
        for pair in list(self.pairs):
            for x in pair:
                try:
                    x.shutdown(2)
                except OSError:
                    pass


road = Road()


# ---------- 에뮬레이터 ----------
def sh(*a, check=True, raw=False):
    r = subprocess.run(["adb", *a], capture_output=True, timeout=120)
    if check and r.returncode:
        raise SystemExit(f"adb {a[:3]} 실패: {r.stderr.decode(errors='replace')[:300]}")
    return r.stdout if raw else r.stdout.decode(errors="replace")


def shell(c, **k): return sh("shell", c, **k)
def shot(n): (OUT / f"{PART}-{n}.png").write_bytes(sh("exec-out", "screencap", "-p", raw=True, check=False))


def screen():
    for _ in range(3):
        shell("uiautomator dump /sdcard/ui.xml", check=False)
        x = shell("cat /sdcard/ui.xml; rm -f /sdcard/ui.xml", check=False)
        # 느린 러너에서 Android의 System UI가 멈췄다는 창이 앱을 가린다. 우리 앱이 멈췄다는 창은 닫지 않는다 (그건 실패다)
        m = "System UI isn" in x and re.search(r'text="Wait"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', x)
        if not m:
            break
        a, b, c, d = map(int, m.groups()); print("System UI가 멈췄다는 창을 닫음"); shell(f"input tap {(a + c) // 2} {(b + d) // 2}"); time.sleep(2)
    return re.sub(r"&#10;", "\n", x)


def find(text, tries=10, part=False):
    pat = re.compile(r'<node [^>]*?text="%s"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"' % (("[^\"]*" + re.escape(text) + "[^\"]*") if part else re.escape(text)))
    for _ in range(tries):
        x = screen()
        if m := pat.search(x):
            a, b, c, d = map(int, m.groups())
            return (a + c) // 2, (b + d) // 2
        time.sleep(0.7)
    return None


def tap(text, part=False):
    at = find(text, part=part)
    if not at:
        shell("input swipe 500 1700 500 700 300")
        at = find(text, 4, part)
    if not at:
        shot("missing")
        raise SystemExit(f"'{text}'을 화면에서 찾지 못함")
    shell(f"input tap {at[0]} {at[1]}")


def hold(text):
    """꾹 누른다"""
    x, y = find(text, part=True); shell(f"input swipe {x} {y} {x} {y} 900"); time.sleep(.7)


def still(text):
    """자리가 멈춘 뒤 누른다: 글을 넣으면 키보드가 올라오며 창이 움직여, 먼저 본 자리를 누르면 빗나간다"""
    at = None
    for _ in range(6):
        was, at = at, find(text)
        if at and at == was:
            break
    tap(text)


def tall(text):
    """그 글이 든 칸의 높이"""
    m = re.search(r'text="[^"]*%s[^"]*"[^>]*?bounds="\[\d+,(\d+)\]\[\d+,(\d+)\]"' % re.escape(text), screen()); return int(m[2]) - int(m[1]) if m else 0


def size(name): tap("글자 크기"); find("실시간 글의 크기"); tap(name); time.sleep(.8)


def see(name, text, tries=12): ok(name, find(text, tries, part=True) is not None, f"화면에 '{text}' 없음")
def until(f, sec=30):
    end = time.time() + sec
    while time.time() < end:
        if v := f():
            return v
        time.sleep(0.2)
    return f()


def open_app(): shell(f"am start -W -n {P}/app.voicenotes.rectest.MainActivity"); time.sleep(1.5)


def install(apk):
    sh("uninstall", P, check=False)
    sh("install", "-r", apk)
    for p in ("RECORD_AUDIO", "POST_NOTIFICATIONS"):
        shell(f"pm grant {P} android.permission.{p}", check=p == "RECORD_AUDIO")     # 알림 권한은 Android 13부터
    open_app()


def address(a):
    tap("주소 붙여넣기")
    find("다음")
    shell(f"input text '{a}'")
    still("다음")


def password(p):
    find("로그인")
    shell(f"input text '{p}'")
    still("로그인")


def setting(*names):
    """[설정]에서 차례로 누르고 홈으로 돌아온다"""
    tap("설정"); find("노트북 연결")
    for n in names: tap(n, part=True); time.sleep(0.7)
    tap("홈"); find("듣는 언어", 5, True); time.sleep(0.5)


def view(name, now="보기: "):
    """번역 화면의 [보기]에서 고른다"""
    tap(now, part=True); find("무슨 말을 보여 줄까요?"); tap(name); time.sleep(.7)


def keep():
    """다 보낸 뒤에도 휴대폰에 소리를 남긴다 (휴대폰과 노트북의 소리를 견줘 보려고)"""
    setting("노트북에 저장한 뒤에도 휴대폰에 소리 남기기")


def english():
    """가짜 받아쓰기에는 영어 말이 있다. 이 브랜치의 서버는 앞의 두 언어만 받아써서 일본어는 뺀다"""
    see("처음에는 한국어와 일본어", "듣는 언어: 한국어 · 일본어"); tap("듣는 언어", True); find("내가 쓰는 언어"); tap("영어"); tap("일본어"); time.sleep(0.5); shot("langs"); tap("확인")
    see("고른 언어가 보임", "듣는 언어: 한국어 · 영어")


def wavs(): return shell("ls /sdcard/Music/VoiceNotes 2>/dev/null", check=False).split()


def connect():
    install(CI_APK)
    address(ORIGIN)
    tap("연결")
    password(PW)
    see("연결됨", "노트북에 연결돼 있어요")
    english(); keep()


def sess(): return next(iter(A.SESSIONS.values()), None)
def meta(i): return A.get_meta(i) or {}


def last_wav():
    """휴대폰에 저장된 가장 새 녹음의 소리"""
    f = shell("ls -t /sdcard/Music/VoiceNotes").split()[0]
    sh("pull", f"/sdcard/Music/VoiceNotes/{f}", str(OUT / "phone.wav"))
    with wave.open(str(OUT / "phone.wav")) as w:
        return w.readframes(w.getnframes())


def same(name, rec_id):
    until(lambda: meta(rec_id).get("status") in ("done", "recorded", "summarizing"), 40)
    find("녹음 시작", 15)
    with wave.open(str(A.RECORDINGS_DIR / f"{rec_id}.wav")) as w:
        srv = w.readframes(w.getnframes())
    ph = last_wav()
    n = next((i for i in range(0, min(len(srv), len(ph)), 2) if srv[i:i + 2] != ph[i:i + 2]), None) if srv != ph else None
    ok(f"{name}: 노트북과 휴대폰의 소리가 바이트까지 같음 ({len(ph) / 32000:.1f}초)", srv == ph and len(ph) > 32000 * 5 and len(set(ph)) > 200, (len(srv), len(ph), n))


def start(what="녹음 시작"):
    old = set(A.SESSIONS)
    tap(what)
    ok("노트북에 녹음이 생김", until(lambda: set(A.SESSIONS) - old, 20))
    return sess()


def report(): return shell(f"cat /data/data/{P}/files/last.txt")


def part1():
    install(REL_APK)
    address("http://a.trycloudflare.com"); see("http 주소는 거절", "https로 시작하는"); tap("확인")
    address("https://github.com/a/b/releases/download/c/d.apk"); see("앱 설치 QR은 알려 줌", "앱을 설치하는 QR"); tap("확인")
    address(ORIGIN); see("연결 전에 주소를 보여 줌", "10.0.2.2"); tap("연결")
    see("올리는 앱은 시험용 인증서를 거절", "안전한 연결을 확인하지 못해"); shot("reject"); tap("확인")

    install(CI_APK); shot("first")
    address(ORIGIN); tap("연결"); password("wrong-" + PW)
    see("틀린 비밀번호", "비밀번호가 맞지 않아요"); shot("wrong")
    password(PW); see("맞는 비밀번호", "노트북에 연결돼 있어요"); shot("ready"); english(); keep()
    model, ver, name = (shell(c).strip() for c in ("getprop ro.product.model", "getprop ro.build.version.release", "settings get global device_name"))
    ok("노트북에 기종과 버전과 이름을 알림", re.fullmatch(rf"VoiceNotesAndroid/\d+ \({re.escape(model)}; Android {re.escape(ver)}\)", said.get("ua", "")) and said["name"] == (name if name != "null" else ""), (said, model, ver, name))
    n = said["n"]; ok("첫 화면에 가만히 있어도 1분마다 알림", until(lambda: said["n"] > n, 70), said)
    tap("설정"); find("노트북 연결"); shot("settings"); shell("input swipe 500 1700 500 700 300"); time.sleep(1); shot("settings2"); tap("홈"); time.sleep(1)

    s = start(); rid = s.id
    see("보내는 중 표시", "노트북으로 보내는 중"); time.sleep(4)
    see("받은 글이 보임", "발표 자료부터"); shot("rec")
    s._level_check, s.quiet = (lambda: None), True
    # 에뮬레이터 마이크가 0만 내면 앱은 더 급한 "소리가 안 들어와요"를 먼저 보여 준다: 그때는 그 안내가 나오는지 본다
    if find("소리가 작아요", 12, True): ok("소리가 작다고 알림", True)
    else: see("소리가 작다고 알림 (마이크가 0만 내서 안 들어온다는 안내로 확인)", "마이크에서 소리가 안 들어와요")
    shot("quiet")
    s.quiet = False; time.sleep(1.5); ok("괜찮아지면 안내가 사라짐", find("소리가 작아요", 1, True) is None)
    print(shell(f"dumpsys activity services {P} | grep -m1 isForeground=true").strip()[:60])
    shell("input keyevent KEYCODE_SLEEP"); time.sleep(2)
    shell("dumpsys battery unplug"); shell("dumpsys deviceidle force-idle", check=False); print("깊은 절전:", shell("dumpsys deviceidle get deep", check=False).strip())
    a = s.total; time.sleep(15)
    ok("화면이 꺼지고 깊은 절전이어도 소리가 감", (s.total - a) / 16000 > 13, (s.total - a) / 16000)
    ws = s.ws; road.cut(); t = time.time()
    until(lambda: s.ws is None, 10); b = s.total; time.sleep(30 - (time.time() - t)); road.up = True
    ok("끊긴 30초 동안 노트북은 못 받음", s.total == b and s.ws is None)
    ok("다시 붙음", until(lambda: s.ws not in (None, ws), 25)); print(f"다시 붙기까지 {time.time() - t - 30:.1f}초")
    ok("밀린 소리를 따라잡음", until(lambda: s.total > b + 16000 * 30, 25), s.total - b)
    shell("dumpsys deviceidle unforce", check=False); shell("dumpsys battery reset")
    shell("input keyevent KEYCODE_WAKEUP"); shell("wm dismiss-keyguard"); time.sleep(1.5); shot("wake")
    tap("번역"); ok("녹음 중에 번역으로 바꿈", until(lambda: s.shown == "translate", 10), s.shown); time.sleep(5); shot("translate")
    see("번역이 보임", "시연을 금요일로")
    ok("원문은 숨겨 둠", find("Could we move", 1, True) is None)
    ok("글을 차분하게 받겠다고 알림", "calm=1" in said["stream"], said["stream"]); ok("통역만 볼 때 한국어 말은 숨겨 둠", find("발표 자료부터", 1, True) is None)
    view("한국어로 한 말도 함께"); see("한국어로 한 말도 보임", "발표 자료부터"); ok("원문은 아직 숨겨 둠", find("Could we move", 1, True) is None); shot("korean")
    view("외국어 원문까지 모두"); see("원문까지 보임", "Could we move"); shot("original")
    tap("모두 보기", True); find("무엇을 볼까요?"); tap("영어로 한 말만"); time.sleep(1); shot("pick")
    ok("고른 언어만 보임", find("발표 자료부터", 1, True) is None and find("시연을 금요일로", 3, True) is not None)
    view("외국어로 한 말의 통역만")
    tap("녹음"); ok("다시 녹음으로 바꿈", until(lambda: s.shown != "translate", 10), s.shown)
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60))
    same("화면 끄고 30초 끊긴 녹음", rid); time.sleep(1); shot("done")
    see("다 보냈다고 알림", "노트북에 저장했어요")
    ok("녹음이 하나만 생김", len(A.read_meta()) == 1, len(A.read_meta()))
    r = report(); print(r); ok("빠진 소리 0초, 끊긴 것 기록", "녹음되지 않은 소리 0.00초" in r and "모두 보냄" in r and "이상한 답" not in r)
    ok("소리를 줄여서 보냄", (m := re.search(r"압축하지 않은 소리의 (\d+)%", r)) is not None and int(m[1]) < 90, r)
    ok("결과에 주소나 비밀번호가 없음", not any(x in r for x in (PW, "10.0.2.2", *tokens)))
    ok("쥐고 있던 WakeLock을 놓음", "VoiceNotesTest:rec" not in "".join(x for x in shell("dumpsys power").splitlines() if "_WAKE_LOCK " in x and "ACQ=" in x))


def watching(rid):
    """다른 기기의 녹음을 함께 본다. 끝나면 그 녹음의 글로 넘어간다 (rid: 이미 끝난 녹음을 빌려 쓴다)"""
    line = lambda k, t, lang, tr=None: {"speaker": k, "start": 0.0, "end": 1.0, "text": t, "lang": lang, "tr": tr}
    rows = [line(1, "첫 번째 말이에요", "ko"), line(2, "Second words", "en", "두 번째 통역이에요")]
    up = lambda n: {"type": "update", "from": n, "lines": rows[n:], "names": {"1": "화자 1", "2": "화자 2"}, "open": {"speaker": None, "text": ""}, "tentative": "", "draft": "", "lang": "en"}
    def status(**k): Air.now = {**Air.now, **k}; Air.log.append({"type": "status", **Air.now})
    Air.hello = lambda: up(0)
    tap("홈") if find("홈", 1) else None
    ok("다른 녹음이 없으면 카드도 없음", find("실시간으로 보기", 1) is None)
    Air.item = {"id": rid, "title": "함께 볼 회의", "seconds": 65}
    see("다른 기기의 번역을 알려 줌", "다른 기기에서 번역하고 있어요", 20); see("제목도 보임", "함께 볼 회의"); shot("air")
    n = len(A.SESSIONS); tap("실시간으로 보기"); see("지금까지의 통역이 보임", "두 번째 통역이에요"); a = tall("두 번째 통역이에요"); size("가장 크게"); b = tall("두 번째 통역이에요"); ok("글자를 키움", b > a * 1.4 > 0, (a, b)); shot("watch-big"); size("보통"); ok("글자를 되돌림", tall("두 번째 통역이에요") == a); see("보는 중이라고 알림", "실시간으로 보는 중"); shot("watch")
    rows.append(line(2, "Third words", "en", "세 번째 통역이에요")); Air.log.append(up(2)); see("새 통역이 바로 보임", "세 번째 통역이에요")
    view("외국어 원문까지 모두"); see("원문도 보임", "Third words"); view("외국어로 한 말의 통역만")
    # 차분하게: 완성되지 않은 글은 보이지 않는다. 빠르게로 바꾸면 새로 붙어 바로 보인다
    ok("처음에는 차분하게 받음", Air.calm == "1", Air.calm)
    half = {**line(2, "Half words", "en", ""), "tr_pending": True, "tr_parts": [["반쯤 된 통역", True]]}
    Air.hello = lambda: {**up(0), "lines": rows + [half], "draft": "말하는 도중의 통역"}
    Air.log.append({**up(3), "lines": [half], "draft": "말하는 도중의 통역"}); time.sleep(1.5)
    ok("완성되지 않은 통역은 숨김", find("반쯤 된 통역", 1, True) is None and find("말하는 도중의", 1, True) is None and find("세 번째 통역이에요", 2, True) is not None); shot("calm")
    tap("보기: ", part=True); tap("나오는 속도"); find("글이 나오는 속도"); shot("pace"); tap("빠르게: ", part=True)
    see("빠르게 하면 도중의 통역도 보임", "말하는 도중의 통역"); see("다듬는 중인 통역도 보임", "반쯤 된 통역"); ok("빠르게 받겠다고 알림", Air.calm is None, Air.calm); shot("fast")
    Air.hello = lambda: up(0); Air.log.append(up(3)); tap("보기: ", part=True); tap("나오는 속도"); find("글이 나오는 속도"); tap("차분하게: ", part=True); ok("다시 차분하게", until(lambda: Air.calm == "1", 10), Air.calm)
    status(connected=False); see("녹음하는 기기가 끊기면 알림", "연결이 잠깐 끊겼어요"); status(connected=True)
    j = Air.joined; road.cut(); see("내 연결이 끊기면 알림", "다시 잇고 있어요", 15)
    rows.append(line(1, "Fourth words", "en", "네 번째 통역이에요")); road.up = True
    see("다시 붙으면 그사이 글까지 보임", "네 번째 통역이에요", 20); ok("새로 붙음", Air.joined > j)
    Air.log.append({**up(3), "from": 9}); j = Air.joined; ok("빠진 줄이 있으면 처음부터 다시 받음", until(lambda: Air.joined > j, 10)); see("글은 그대로 보임", "네 번째 통역이에요")
    status(mode="notes"); see("녹음으로 바뀌면 글이 차례로 보임", "첫 번째 말이에요"); shot("watch-notes")
    rows += [line(1 + i % 2, f"{i}번 줄이에요. 길게 이어지는 회의의 말이에요.", "ko") for i in range(40)]; Air.log.append(up(4)); time.sleep(1); see("줄이 많이 늘어도 보임", "39번 줄이에요"); shot("watch-long")
    shell("input swipe 500 700 500 1700 200"); time.sleep(1.5); rows.append(line(1, "맨 끝 말이에요", "ko")); Air.log.append(up(44)); time.sleep(1.5); shot("watch-up")
    Air.full = True; road.cut(); time.sleep(.5); road.up = True; see("자리가 없으면 알림", "이미 5대에서", 20); Air.full = False; tap("다시 해 보기"); see("자리가 나면 다시 봄", "실시간으로 보는 중")
    with A.auth._lock:
        d = A.auth._load(); A.auth._save({**d, "sessions": {}})
    road.cut(); time.sleep(1); road.up = True; see("보는 중에 로그인이 풀리면 알림", "로그인이 풀렸어요", 20); shot("watch-login")
    tap("뒤로"); tap("비밀번호 넣기"); password(PW); see("다시 연결됨", "노트북에 연결돼 있어요")
    find("실시간으로 보기", 20); tap("실시간으로 보기"); see("다시 함께 봄", "실시간으로 보는 중")
    Air.log.append({"type": "final", "id": rid, "lines": rows}); see("끝나면 알림", "녹음이 끝났어요"); shot("watch-end"); Air.item = None
    tap("글과 통역 보기"); see("끝난 녹음의 글로 넘어감", "발표 자료부터"); tap("뒤로")
    ok("끝나면 카드가 사라짐", until(lambda: find("녹음 시작", 1) and find("실시간으로 보기", 1) is None, 25)); ok("보기만 해서는 녹음이 생기지 않음", len(A.SESSIONS) == n)


def part3():
    """끝난 녹음을 휴대폰에서 다시 보고 요약하고 치운다"""
    connect(); s = start(); rid = s.id; time.sleep(5); see("받은 글이 보임", "발표 자료부터")
    tap("★ 중요 표시"); ok("중요 표시를 노트북에 알림", until(lambda: len(said.get("marks", [])) == 1, 8), said.get("marks")); see("표시한 수가 보임", "중요 표시 · 1곳")
    ok("표시한 때가 맞음", abs(said["marks"][0] - s.total / 16000) < 6, (said["marks"], s.total / 16000)); size("아주 크게"); shot("rec-big"); size("보통")
    road.cut(); time.sleep(1); tap("★ 중요 표시", True); see("끊겨 있어도 표시됨", "중요 표시 · 2곳"); ok("아직 모름", len(said["marks"]) == 1); road.up = True
    ok("다시 붙으면 모두 알림", until(lambda: len(said["marks"]) == 2, 25), said["marks"]); time.sleep(2); tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("짧은 녹음", rid)
    watching(rid)
    # 녹음이 끝난 뒤에 켠다: 미리 켜 두면 마무리하면서 저절로 요약한다
    A.settings.engines = lambda order=None: [A.settings.Engine("ollama", "fake-model", "http://127.0.0.1:9")]
    ok("끝난 뒤 홈에는 글이 없음", find("발표 자료부터", 1, True) is None); shot("home"); tap("마지막 녹음 보기"); see("끝난 녹음의 글을 다시 봄", "발표 자료부터"); shot("note")
    ok("표시가 없으면 단추도 없음", find("중요 표시", 1, True) is None); hold("발표 자료부터"); tap("중요 표시"); ok("꾹 누른 말에 표시함", until(lambda: len(meta(rid).get("marks") or []) == 1, 10), meta(rid).get("marks"))
    see("별이 보임", "★ 중요 표시 1곳"); shot("star"); tap("★ 중요 표시 1곳", True); see("표시한 말을 모아 봄", "중요 표시한 말"); shot("stars"); tap("닫기")
    hold("발표 자료부터"); tap("중요 표시 지우기"); ok("표시를 지움", until(lambda: meta(rid).get("marks") == [], 10), meta(rid).get("marks")); time.sleep(1)
    ok("휴대폰의 소리를 들을 수 있음", find("휴대폰에 저장된 소리 듣기", 3) is not None)
    # 재생 막대가 계속 움직이는 동안에는 uiautomator가 화면을 읽지 못한다: 소리가 나는지는 시스템에 묻고, 같은 자리를 눌러 멈춘다
    uid = re.search(r"uid:(\d+)", shell(f"pm list packages -U {P}")).group(1)
    playing = lambda: [x.strip() for x in shell("dumpsys audio").splitlines() if "AudioPlaybackConfiguration" in x and f"u/pid:{uid}/" in x and "state:started" in x]
    x, y = find("휴대폰에 저장된 소리 듣기"); ok("틀기 전에는 조용함", not playing()); shell(f"input tap {x} {y}")
    ok("소리를 틂", until(playing, 8), [l for l in shell("dumpsys audio").splitlines() if "u/pid" in l][-5:]); shot("play")
    shell(f"input tap {x} {y}"); ok("다시 누르면 멈춤", until(lambda: not playing(), 5)); see("단추가 돌아옴", "휴대폰에 저장된 소리 듣기")
    tap("요약"); see("아직 요약이 없음", "아직 요약이 없어요"); tap("요약 만들기")
    see("어디서 만드는지 알려 줌", "밖으로 나가지 않아요"); shot("engine"); tap("만들기")
    see("만드는 중", "요약을 만드는 중"); see("다 만들면 저절로 보임", "가짜 간략이에요", 25); see("상세도 보임", "가짜 상세예요"); shot("summary")
    tap("더보기"); tap("이름 바꾸기"); find("바꾸기"); shell("input text Demo"); tap("바꾸기")
    ok("이름을 바꿈", until(lambda: meta(rid).get("title") == "Demo", 10), meta(rid).get("title"))
    tap("더보기"); shot("menu"); tap("휴지통으로 옮기기"); see("묻고 나서 옮김", "휴지통으로 옮길까요?"); tap("옮기기")
    ok("휴지통에 있음", until(lambda: meta(rid).get("deleted_at"), 10)); time.sleep(1.5)
    tap("지난 녹음"); see("목록에서는 사라짐", "아직 녹음이 없어요")
    tap("휴지통 (1)"); see("휴지통에는 있음", "Demo", 8); shot("trash"); tap("Demo", True); tap("되살리기")
    ok("되살림", until(lambda: not meta(rid).get("deleted_at"), 10)); time.sleep(1.5); tap("뒤로"); time.sleep(1)
    tap("지난 녹음으로 돌아가기"); see("목록에 다시 보임", "Demo"); see("목록에 짧은 요약도 보임", "가짜 간략이에요"); shot("list")
    tap("제목, 요약, 대화에서 찾기"); time.sleep(1); shell("input text zzz"); see("없으면 없다고 알림", "찾은 녹음이 없어요"); still("지우기"); time.sleep(.5); shell("input text demo"); see("찾은 말이 보임", "찾은 말이에요"); ok("찾는 말을 물어봄", said["q"] == "demo", said["q"]); shot("find")
    tap("찾은 말이에요", True); see("찾은 녹음의 글로 감", "발표 자료부터"); tap("뒤로"); see("찾던 것이 그대로 있음", "찾은 말이에요"); still("지우기"); time.sleep(1)
    see("지우면 모두 보임", "가짜 간략이에요")
    hold("Demo"); tap("공유하기"); see("무엇을 공유할지 고름", "무엇을 공유할까요?"); shot("share"); tap("간략 요약")
    ok("보낼 앱을 고르는 화면이 뜸", until(lambda: "hooser" in "".join(x for x in shell("dumpsys activity activities").splitlines() if "ResumedActivity" in x), 10)); time.sleep(1.5); shot("chooser"); shell("input keyevent KEYCODE_BACK"); time.sleep(1); find("지난 녹음", 5)
    hold("Demo"); see("꾹 누르면 할 일이 나옴", "정확하게 다시 받아쓰기"); shot("hold"); tap("이름 바꾸기"); find("바꾸기"); shell("input text 2"); still("바꾸기")
    ok("목록에서 이름을 바꿈", until(lambda: meta(rid).get("title") == "Demo2", 10), meta(rid).get("title")); see("목록에도 바뀐 이름", "Demo2")
    hold("Demo2"); tap("휴지통으로 옮기기"); tap("옮기기"); ok("목록에서 휴지통으로", until(lambda: meta(rid).get("deleted_at"), 10)); time.sleep(1.5)
    tap("휴지통 (1)"); hold("Demo2"); see("휴지통에서는 지우기도", "완전히 지우기"); tap("되살리기"); ok("목록에서 되살림", until(lambda: not meta(rid).get("deleted_at"), 10)); time.sleep(1.5)
    tap("지난 녹음으로 돌아가기"); see("다시 보임", "Demo2")
    road.cut(); tap("Demo", True); see("끊기면 까닭을 알려 줌", "노트북에 연결하지 못했어요", 25); shot("offline"); road.up = True
    tap("다시 해 보기"); see("다시 이어짐", "발표 자료부터", 20)
    tap("더보기"); tap("휴지통으로 옮기기"); tap("옮기기"); until(lambda: meta(rid).get("deleted_at"), 10); time.sleep(1.5)
    tap("휴지통 (1)"); tap("Demo", True); tap("더보기"); tap("완전히 지우기"); see("되돌릴 수 없다고 알림", "되돌릴 수 없어요"); tap("완전히 지우기")
    ok("노트북에서 지워짐", until(lambda: not meta(rid) and not list(A.RECORDINGS_DIR.glob(rid + "*")), 10))
    # 남긴 소리를 손으로 지우고, 남기기를 끄면 저절로 지워지는지
    time.sleep(1.5); tap("홈"); find("녹음 시작", 5)
    ok("남긴 소리가 휴대폰에 있음", len(wavs()) == 1, wavs())
    tap("설정"); tap("휴대폰에 남은 소리 지우기"); see("묻고 나서 지움", "휴대폰에 남은 소리를 지울까요?"); shot("clean"); tap("지우기")
    ok("휴대폰에서 지워짐", until(lambda: not wavs(), 10), wavs()); see("없다고 알림", "휴대폰에 남은 소리가 없어요"); tap("홈"); keep()
    s = start(); rid = s.id; time.sleep(6); n = len(shell("ls -A /sdcard/Music/VoiceNotes").split()); ok("녹음하는 동안에는 휴대폰에 있음", n == 1, n)
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); see("저장했다고 알림", "노트북에 저장했어요", 15)
    ok("노트북에 저장된 뒤 휴대폰에서 저절로 지워짐", until(lambda: not shell("ls -A /sdcard/Music/VoiceNotes", check=False).split(), 25), wavs()); shot("auto")
    with wave.open(str(A.RECORDINGS_DIR / f"{rid}.wav")) as w: ok("노트북에는 소리가 있음", w.getnframes() > 16000 * 5, w.getnframes())
    # 휴대폰에 소리가 없으면 노트북의 소리를 듣는다
    got = []; real_audio = A.find_audio_path
    A.find_audio_path = lambda i: (got.append(i), real_audio(i))[1]
    tap("마지막 녹음 보기"); at = find("노트북에 저장된 소리 듣기"); ok("노트북의 소리를 들을 수 있음", at is not None); shot("far")
    shell(f"input tap {at[0]} {at[1]}"); ok("노트북의 소리를 틂", until(playing, 10) and rid in got, got); shot("far-play"); shell(f"input tap {at[0]} {at[1]}")
    ok("다시 누르면 멈춤", until(lambda: not playing(), 8)); A.find_audio_path = real_audio
    # 휴지통 비우기
    tap("더보기"); tap("휴지통으로 옮기기"); tap("옮기기"); until(lambda: meta(rid).get("deleted_at"), 10); time.sleep(1.5)
    tap("지난 녹음"); tap("휴지통 (1)"); find("휴지통 비우기"); shot("empty"); tap("휴지통 비우기"); see("비우기 전에 물음", "되돌릴 수 없어요"); tap("모두 지우기")
    ok("휴지통을 비움", until(lambda: not meta(rid) and not list(A.RECORDINGS_DIR.glob(rid + "*")), 10)); see("비었다고 알림", "휴지통이 비어 있어요"); tap("홈"); find("녹음 시작", 5)
    ok("휴대폰에 글 파일이 없음", not shell("ls -A /sdcard/Documents/VoiceNotes 2>/dev/null", check=False).split())
    # 노트북에 있는 소리가 짧으면 지우지 않고, 맞는 것을 확인하면 지운다
    phone, real = lambda: shell("ls -A /sdcard/Music/VoiceNotes", check=False).split(), A.read_meta
    s = start(); rid = s.id; time.sleep(6)
    A.read_meta = lambda: [{**m, "duration": 1.0} if m["id"] == rid else m for m in real()]
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); see("저장했다고 알림", "노트북에 저장했어요", 20); time.sleep(12)
    ok("노트북 소리가 짧으면 휴대폰에 그대로 둠", len(phone()) == 1, phone())
    A.read_meta = real; A.patch_meta(rid, duration=s.total / 16000)
    ok("맞는 것을 확인하면 지움", until(lambda: not phone(), 70), phone())
    # 노트북에서 소리만 지운 녹음이면 휴대폰의 마지막 소리를 지우지 않는다
    s = start(); rid = s.id; time.sleep(6); A.read_meta = lambda: [{**m, "audio_deleted": "x"} if m["id"] == rid else m for m in real()]
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); see("저장했다고 알림", "노트북에 저장했어요", 20); time.sleep(8)
    ok("노트북에 소리가 없으면 휴대폰에 그대로 둠", len(phone()) == 1, phone()); A.read_meta = real
    tap("설정"); tap("휴대폰에 남은 소리 지우기"); see("지우기 전에 확인되지 않았다고 알림", "확인되지 않았어요"); shot("only"); tap("취소")


def part2():
    connect()
    # 1. 옛 연결에 밀려 있던 소리가 새 연결 뒤에 도착
    s = start(); time.sleep(4); ws = s.ws
    road.held = {p: [] for p in road.pairs}; time.sleep(2)
    for c, _ in list(road.held):
        try:
            c.shutdown(2)      # 휴대폰 쪽만 끊는다. 서버는 옛 연결이 살아 있다고 안다
        except OSError:
            pass
    ok("옛 연결이 남은 채 다시 붙음", until(lambda: s.ws not in (None, ws), 30)); time.sleep(1)
    held, road.held = road.held, None
    late = sum(len(d) for v in held.values() for d in v)
    for (_, u), v in held.items():
        for d in v:
            try:
                u.sendall(d)
            except OSError:
                pass
    print(f"늦게 온 {late}바이트"); time.sleep(3)
    # 2. 녹음 중에 로그인이 풀림
    with A.auth._lock:
        d = A.auth._load(); A.auth._save({**d, "sessions": {}})
    road.cut(); time.sleep(1); road.up = True
    see("로그인이 풀렸다고 알림", "로그인이 풀렸어요", 20); shot("expired")
    n = s.total; time.sleep(3); ok("로그인 전에는 보내지 않음", s.total == n)
    tap("비밀번호 넣기"); password(PW)
    ok("로그인하면 같은 녹음에 이어 보냄", until(lambda: s.ws is not None and s.total > n + 16000 * 5, 30)); rid = s.id
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("늦은 소리와 로그인 만료", rid); shot("relogin")

    # 3. 앱이 강제로 꺼진 뒤
    s = start(); rid = s.id; time.sleep(12)
    shell(f"kill -9 $(pidof {P})"); ok("앱이 꺼짐", until(lambda: s.ws is None, 15)); time.sleep(3)
    open_app(); shot("after-kill")
    ok("다시 열면 남은 소리를 보내고 마무리", until(lambda: rid not in A.SESSIONS, 60)); same("강제로 꺼진 녹음", rid)
    ok("녹음이 더 생기지 않음", len(A.read_meta()) == 2, len(A.read_meta()))

    # 4. 전화 (에뮬레이터가 못 하면 적어만 둔다)
    s = start(); rid = s.id; time.sleep(4)
    sh("emu", "gsm", "call", "5551234", check=False); time.sleep(3); shell("input keyevent KEYCODE_CALL"); time.sleep(6)
    sh("emu", "gsm", "cancel", "5551234", check=False); time.sleep(6); open_app()
    n = s.total; time.sleep(2); ok("전화 뒤에도 녹음과 보내기가 이어짐", s.total > n)
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("전화를 받은 녹음", rid)
    r = report(); print("전화 기록:", [x for x in r.splitlines() if "마이크가" in x])

    # 시험용 마이크 방식: 고른 녹음에만 쓰고 결과에 적힌다
    ok("기본 마이크 방식", "마이크 방식 VOICE_RECOGNITION(기본) · 1초 소리 크기 중간값 -" in r, r[-900:])
    setting("다른 마이크 방식 써 보기"); shot("mic")
    s = start(); rid = s.id; time.sleep(4); tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("다른 마이크 방식", rid)
    ok("고른 방식이 결과에 적힘", "마이크 방식 MIC(시험용)" in report())

    # 5. 이어 붙일 시간이 지남
    A.RESUME_SEC = 4
    s = start(); rid = s.id; time.sleep(6); road.cut()
    ok("노트북이 먼저 마무리함", until(lambda: rid not in A.SESSIONS, 40)); road.up = True
    see("휴대폰에만 저장 중이라고 알림", "휴대폰에만 저장 중", 25); shot("gone"); time.sleep(3)
    tap("중지"); see("전체가 휴대폰에 있다고 알림", "앞의", 20); see("전체 길이가 맞음", "전체 2"); shot("gone-done")
    ok("저절로 두 번 저장하지 않음", len(A.read_meta()) == 5, len(A.read_meta()))
    ph = last_wav(); tap("전체 소리 올리기")
    ok("고르면 파일로 올림", until(lambda: len(A.read_meta()) == 6, 40))
    up = next(m for m in A.read_meta() if m.get("source") == "upload")
    ok("올린 파일이 휴대폰 WAV와 같음", next(A.ORIGINALS_DIR.glob(up["id"] + ".*")).read_bytes() == (OUT / "phone.wav").read_bytes() and len(ph) > 0)
    see("다 올렸다고 알림", "노트북에 저장했어요"); shot("uploaded")

    # 6. 줄인 소리를 모르는 옛 노트북: 앱이 PCM 그대로 보낸다
    A.PACK, A.RESUME_SEC = False, 120
    s = start(); rid = s.id; time.sleep(6); tap("중지")
    ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("옛 노트북에 PCM으로 보낸 녹음", rid)
    r = until(lambda: (x := report()) and "모두 보냄" in x and x, 15) or report()
    ok("줄이지 않고 보냄", "압축하지 않은 소리의 100%" in r, r[-400:])
    A.PACK = True

    # 7. 노트북이 줄인 소리를 풀지 못하면 한 번 끊긴 뒤 PCM으로 이어 보낸다
    real = A.unpack
    def bad(_): raise ValueError("시험")
    s = start(); rid = s.id; time.sleep(4); n = s.total; A.unpack = bad; time.sleep(7)
    ok("풀지 못해도 PCM으로 이어짐", s.total > n + 16000 * 4, s.total - n); A.unpack = real
    tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("줄이다가 PCM으로 바뀐 녹음", rid)
    r = until(lambda: (x := report()) and "모두 보냄" in x and x, 15) or report()
    ok("한 번만 끊김", "끊긴 횟수 1" in r and "그대로 보냄" in r, r[-600:])



def part4():
    """앱 안에서 새 버전으로 바꾼다. 릴리스 목록과 앱 파일은 가짜 GitHub(9444)가 준다"""
    import hashlib
    import fastapi
    from fastapi.responses import FileResponse
    next_apk, hub, rel = Path(CI_APK).with_name("app-ci-next.apk"), fastapi.FastAPI(), []
    def offer(code, apk, sha=None):
        b = Path(apk).read_bytes()
        rel[:] = [{"tag_name": f"android-test-{code}", "draft": False, "assets": [{"name": "voice-notes-test.apk", "size": len(b), "digest": "sha256:" + (sha or hashlib.sha256(b).hexdigest()),
                                                                                "browser_download_url": f"https://10.0.2.2:9444/app/{code}"}]}]
        files[code] = apk
    files = {}
    asked = []
    @hub.get("/releases")
    def releases(): asked.append(1); return rel
    @hub.get("/app/{code}")
    def app(code: int): return FileResponse(files[code])
    threading.Thread(target=uvicorn.Server(uvicorn.Config(hub, host="0.0.0.0", port=9444, log_level="error", ssl_certfile="tls/cert.pem", ssl_keyfile="tls/key.pem")).run, daemon=True).start()
    version = lambda: int(re.search(r"versionCode=(\d+)", shell(f"dumpsys package {P}")).group(1))

    def check():
        """설정을 끝까지 내린 뒤 누른다. 새 버전이 있으면 홈으로 돌아오고, 없으면 설정에 남는다"""
        tap("설정"); find("노트북 연결"); shell("input swipe 500 1700 500 700 300"); time.sleep(1); n = len(asked)
        tap("새 버전 확인"); ok("새 버전을 물어봄", until(lambda: len(asked) > n, 10))

    def allow(how):
        """설치 허용을 바꾸면 Android 11은 앱을 끈다. 다시 열면 앱이 스스로 새 버전을 찾는다"""
        shell(f"appops set {P} REQUEST_INSTALL_PACKAGES {how}"); time.sleep(1); open_app()

    def look():
        check(); ok("새 버전이 있다고 알림", find("새 버전(시험판", 10, True) is not None)

    def go():
        tap("업데이트 (", part=True); find("내려받기"); tap("내려받기")

    def system():
        """Android가 설치를 묻는 화면의 단추 (묻지 않고 바로 바뀌기도 한다)"""
        for _ in range(6):
            x = screen()
            m = re.search(r'<node [^>]*?text="(?:update|install)"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', x, re.I)
            if m: a, b, c, d = map(int, m.groups()); return (a + c) // 2, (b + d) // 2
            if version() == 99: return None
            time.sleep(0.7)
        return None

    def confirm():
        at = system()
        if at: shot("system"); shell(f"input tap {at[0]} {at[1]}")
        return bool(at)
    connect(); was = version(); print("처음", was)
    check(); time.sleep(2); tap("홈"); time.sleep(1); ok("없으면 카드도 없음", find("새 버전(시험판", 1, True) is None)
    offer(99, next_apk, "0" * 64); look(); shot("card")
    allow("deny"); tap("업데이트 (", part=True); see("처음에는 설치 허용을 부탁함", "처음 한 번 설치를 허용해 주세요"); shot("allow"); tap("취소")
    allow("allow"); go(); see("해시가 다르면 설치하지 않음", "올린 것과 달라서", 20); ok("그대로임", version() == was)
    offer(98, REL_APK); look(); go(); confirm(); see("서명이 다르면 Android가 막음", "설치하지 못했어요", 20); ok("그대로임", version() == was); shot("other-key")
    offer(99, next_apk); look(); go(); at = system()
    if at:      # 설치를 묻는 화면을 둔 채 녹음을 시작하면 그 설치는 버려진다
        open_app(); s = start(); rid = s.id
        time.sleep(3); n = s.total; time.sleep(6)
        ok("설치를 기다리다 녹음을 시작해도 녹음이 이어짐", s.total > n + 16000 * 4 and version() == was, (s.total - n, version())); shot("rec-during")
        tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("설치를 버린 녹음", rid)
        look(); go(); print("물어봄", confirm())
    ok("새 버전으로 바뀜", until(lambda: version() == 99, 40), version()); time.sleep(2)
    open_app(); see("노트북 연결이 그대로임", "노트북에 연결돼 있어요"); shot("updated")
    s = start(); rid = s.id; time.sleep(8); tap("중지"); ok("마무리됨", until(lambda: rid not in A.SESSIONS, 60)); same("업데이트한 뒤의 녹음 (설정도 그대로)", rid)


try:
    sh("root", check=False); time.sleep(3); sh("wait-for-device"); sh("logcat", "-c", check=False); sh("logcat", "-G", "8M", check=False)
    shell("settings put global window_animation_scale 0"); shell("settings put secure show_ime_with_hard_keyboard 0")
    {"1": part1, "2": part2, "3": part3, "4": part4}[PART]()
    # 비밀번호와 로그인 표가 기록과 저장한 파일에 그대로 남지 않는다
    log = sh("logcat", "-d", check=False)
    ok("로그에 비밀번호·로그인 표·주소가 없음", tokens and not any(x in log for x in (PW, *tokens)) and "10.0.2.2" not in "".join(x for x in log.splitlines() if "VoiceNotesTest" in x))
    files = shell(f"for f in $(find /data/data/{P} -type f); do cat $f; done", check=False)
    ok("앱의 파일에는 암호로 된 것만 있음", "box" in files and not any(x in files for x in (PW, *tokens)), len(files))
finally:
    shot("end")
    (OUT / f"{PART}-log.txt").write_text(re.sub(re.escape(PW), "***", sh("logcat", "-d", "-t", "4000", check=False)), encoding="utf-8")
print("실패", len(bad), bad)
sys.stdout.flush()
os._exit(bool(bad))     # 서버 스레드가 도는 채로 정리하다 죽는 일이 있어(종료 코드 139) 결과만 내고 바로 끝낸다
