"""작업 표시줄 오른쪽 아래(트레이)의 Voice Notes: 상태를 보여 주고 windows/vn.py로 켜고 끈다. 맥의 menubar/와 같은 메뉴다. 종료해도 서버는 그대로다.

  pythonw windows\\tray.py [--open | --login | --check]
  --open: 켜고 웹페이지까지 연다 (설치 뒤, 시작 메뉴)   --login: 로그인할 때 저절로 켜졌다   --check: 그려 보고 바로 끝낸다 (시험)

pystray의 메뉴는 자기 스레드에서 돌고, 창과 나머지 일은 모두 주 스레드(Tk)에서 한다. 메뉴를 누르면 할 일을 queue에 넣는다.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[0] = str(ROOT)
os.chdir(ROOT)

from windows import common as c  # noqa: E402

PAGE = f"http://localhost:{c.PORT}/"
LOG, SHOW, LOCK = c.RUN / "tray.log", c.RUN / "tray.show", "Local\\VoiceNotesTray"
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "Voice Notes"
STARTING = "켜는 중"


# ---------- 살펴보기 ----------
class Server:
    """맥의 Server.swift와 같다. 웹 서버에는 /health만 묻고(받아쓰기 프로그램을 켜지 않는다) 나머지는 파일로 안다"""

    def __init__(self):
        self._at, self._work = None, ("none", "")
        self.look()

    def look(self) -> None:
        self.tunnel_alive = c.alive("tunnel")
        self.tunnel_on = self.tunnel_alive or c.alive("watch")
        d = c.read_json(c.TUNNEL) if self.tunnel_alive else {}
        self.url = d.get("url") or ""
        self.url_open = d.get("open") is True
        self.url_sec = max(0, int(time.time() - (d.get("at") or 0))) if self.url else 0
        self.has_password = bool(c.read_json(c.AUTH).get("hash"))

    @property
    def ready_url(self) -> str:
        """QR을 보여 줄 주소: 열리는 것을 확인했거나, 오래(90초) 기다렸으면 그냥 보여 준다"""
        return self.url if self.url_open or self.url_sec >= 90 else ""

    def work(self) -> tuple[str, str]:
        """(none|recording|processing, 하는 일)"""
        path = c.DATA / "meta.json"
        try:
            at = path.stat().st_mtime_ns
            if at != self._at:
                now = {x.get("status") for x in json.loads(path.read_text(encoding="utf-8"))}
                self._work = (("recording", "녹음하거나 마무리하는 중") if now & {"recording", "finishing"} else
                              ("processing", "요약하거나 번역하는 중") if "summarizing" in now else
                              ("processing", "글을 만드는 중") if now & {"queued", "transcribing", "converting"} else ("none", ""))
                self._at = at
        except FileNotFoundError:
            return "none", ""
        except (OSError, ValueError, AttributeError):  # 쓰는 도중이면 다음에 다시
            pass
        return self._work

    @staticmethod
    def health() -> tuple[bool, bool]:
        """(웹 서버가 답하나, 받아쓰기 프로그램을 쓸 수 있나)"""
        from windows.tunnel import get
        try:
            w = get("/health")["worker"]
            return True, bool(w.get("usable"))
        except Exception:
            return False, False


# ---------- Windows에 묻고 알리기 ----------
def dark_bar() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 0
    except (ImportError, OSError):
        return True


def message(title: str, text: str, ask: bool) -> bool:
    """ask면 예/아니요 (Enter는 아니요)"""
    import ctypes
    kind = (0x4 | 0x20 | 0x100) if ask else 0x40        # YESNO | 물음표 | 둘째 단추가 기본, 아니면 확인만
    return ctypes.windll.user32.MessageBoxW(None, f"{title}\n\n{text}", "Voice Notes", kind | 0x10000 | 0x40000) == 6  # 앞에, 맨 위에


def auto_on() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0] == auto_command()
    except OSError:
        return False


def auto_command() -> str:
    return f'"{c.python(window=True)}" "{ROOT / "windows" / "tray.py"}" --login'


def set_auto(on: bool) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, auto_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass


# ---------- 앱 ----------
class App:
    def __init__(self, root):
        self.root = root                       # Tk (숨긴 창)
        self.todo: queue.Queue = queue.Queue()  # 다른 스레드가 시킨 일
        self.server = Server()
        self.up = self.usable = False
        self.moving = self.want = self.failed = None
        self.misses = self.unusable = 0
        self.asking, self.asked, self.want_until, self.repaired = False, 0.0, None, False
        self.start_when_known = "--login" in sys.argv
        self.last_url, self.awake, self.dark = self.server.ready_url, False, dark_bar()
        self.state, self.drawn = ("moving", "확인하는 중"), None
        self.phone = Phone(self)
        self.icon = self.make_icon()

    # ---------- 아이콘과 메뉴 ----------
    def make_icon(self):
        import pystray

        from windows.icon import draw

        class Icon(pystray.Icon):
            def _on_notify(self, wparam, lparam):
                if lparam in (0x0202, 0x0205):  # 왼쪽·오른쪽 어느 단추로 눌러도 지금 상태로 만든 메뉴를 편다
                    self._update_menu()
                    lparam = 0x0205
                return super()._on_notify(wparam, lparam)
        return Icon("voice-notes", draw("moving", self.dark), "voice-notes", pystray.Menu(self.items))

    def do(self, fn, *args):
        """메뉴에서 누른 일은 주 스레드에서"""
        return lambda *_: self.todo.put((fn, args))

    def items(self):
        import pystray
        out, s = [], self.server

        def add(text, fn=None, on=True, **kw):
            out.append(pystray.MenuItem(text, self.do(fn) if fn else (lambda *_: None), enabled=bool(fn) and on, **kw))
        idle = self.moving is None and self.want is None
        add("웹페이지 열기", self.use_pc, idle)
        add("휴대폰에서 접속", self.use_phone, idle)
        out.append(pystray.Menu.SEPARATOR)
        add("지금: " + self.state[1])
        if s.tunnel_on:
            add("외부 주소: 새 주소를 받는 중" if not s.url else "외부 주소: 켜짐 (비밀번호로 열려요)" if s.url_open else "외부 주소: 준비하는 중")
        if self.state[0] == "error":
            add("자세한 기록 보기", self.open_log)
        if self.up and self.unusable >= 2:
            add("받아쓰기 프로그램 다시 켜기", self.fix_worker, idle)
        out.append(pystray.Menu.SEPARATOR)
        if s.tunnel_on:
            add("외부 주소 끄기", self.close_tunnel, idle)
        if self.up:
            add("끄기 (외부 주소도 함께)" if s.tunnel_on else "끄기", self.stop, idle)
        else:
            add("켜기", self.start, idle)
        out.append(pystray.Menu.SEPARATOR)
        on = auto_on()
        add("PC를 켤 때 자동 실행 (서버도 켜요)", self.toggle_login, checked=lambda _: on)
        add("앱만 종료 (서버는 계속 켜져 있어요)" if self.up or self.moving else "앱 종료", self.quit)
        return out

    # ---------- 상태 ----------
    def tick(self) -> None:
        """2초마다. 파일은 늘, 웹 서버에는 무언가 하는 중이면 2초, 아니면 10초마다 묻는다"""
        try:
            self.look()
        finally:
            self.root.after(2000, self.tick)

    def pump(self) -> None:
        try:
            while True:
                fn, args = self.todo.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        finally:
            self.root.after(80, self.pump)

    def look(self) -> None:
        self.server.look()
        self.watch_url()
        self.keep_awake()
        if SHOW.exists():  # 이미 떠 있는데 시작 메뉴에서 또 열었다
            SHOW.unlink(missing_ok=True)
            self.use_pc()
        busy = self.phone.visible or self.want or self.moving or self.misses == 1
        if not self.asking and time.monotonic() - self.asked >= (1.5 if busy else 10):
            self.asking, self.asked = True, time.monotonic()
            threading.Thread(target=lambda: self.todo.put((self.answered, self.server.health())), daemon=True).start()
        self.draw()

    def answered(self, ok: bool, usable: bool) -> None:
        self.asking = False
        self.misses = 0 if ok else self.misses + 1
        if ok:
            self.up = True
        elif self.misses >= 2:
            self.up = False
        self.unusable = self.unusable + 1 if ok and not usable else 0
        if ok and usable and self.moving is None:
            self.failed = None
        if self.start_when_known and self.moving is None:
            if ok:
                self.start_when_known = False
            elif self.misses >= 2:
                self.start_when_known = False
                self.start()
        self.go_on(usable)
        self.draw()

    def keep_awake(self) -> None:
        """외부 주소를 켜 두었거나 녹음·처리하는 동안은 PC가 저절로 잠들지 않게 한다. 화면은 평소처럼 꺼지고, 덮개를 닫으면 잠든다.
        이 요청은 부른 스레드에 묶인다: 끝까지 도는 주 스레드에서 부르고, 앱이 끝나면 저절로 풀린다"""
        need = self.server.tunnel_on or (self.up and self.server.work()[0] != "none")
        if need != self.awake:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x1 if need else 0))  # CONTINUOUS | SYSTEM_REQUIRED
            self.awake = need

    def now(self) -> tuple[str, str]:
        if self.moving:
            return "moving", self.moving
        if self.want and not self.up:
            return "moving", "화면을 기다리는 중"
        if self.up:
            kind, text = self.server.work()
            if kind != "none":
                return kind, "녹음 중" if kind == "recording" else text
            if self.unusable >= 2:
                return "error", "받아쓰기 프로그램을 켤 수 없어요"
            return ("error", self.failed) if self.failed else ("ready", "준비됨")
        if self.misses == 0 and not self.failed:
            return "moving", "확인하는 중"
        return ("error", self.failed) if self.failed else ("off", "꺼짐")

    def draw(self) -> None:
        from windows.icon import draw
        self.state, self.dark = self.now(), dark_bar()
        if (self.state, self.dark) != self.drawn:
            if self.drawn is None or (self.state[0], self.dark) != (self.drawn[0][0], self.drawn[1]):
                self.icon.icon = draw(self.state[0], self.dark)
            self.icon.title = ("voice-notes: " + self.state[1])[:120]
            self.drawn = (self.state, self.dark)
        self.phone.draw()

    # ---------- 두 가지 방법 ----------
    def use_pc(self) -> None:
        self.begin("pc")

    def use_phone(self) -> None:
        self.begin("phone")

    def begin(self, want: str) -> None:
        if self.moving or self.want:
            return
        self.want, self.want_until, self.repaired = want, None, False
        if want == "phone" and self.server.has_password:
            self.phone.show()  # 기다리는 동안 무엇을 하는지 창에서 보여 준다
        if self.up:
            self.asked = 0.0
            self.look()
        else:
            self.start()

    def go_on(self, usable: bool) -> None:
        """서버가 답하면 하려던 일을 이어서 한다"""
        if not self.want or self.moving:
            return
        if not self.up or self.misses:
            if self.misses >= 2 and self.want_until is None:
                self.start()  # 켜진 줄 알았는데 꺼져 있었다
            elif self.want_until and time.monotonic() > self.want_until:
                self.want, self.failed = None, "켰는데 화면이 답하지 않아요"
                message("화면이 아직 답하지 않아요", "잠시 뒤 메뉴에서 다시 눌러 주세요. 그래도 안 되면 [끄기] 다음 [켜기]를 눌러 보세요.", False)
            return
        if not usable and not self.repaired and self.server.work()[0] == "none":
            self.repaired = True
            self.start()
            return
        want, self.want = self.want, None
        if want == "pc":
            webbrowser.open(PAGE)
        elif self.server.tunnel_on:
            self.phone.show()
        else:
            self.open_tunnel()

    # ---------- 켜고 끄기 ----------
    def run(self, args: list[str], what: str, done) -> None:
        if self.moving:
            return
        self.moving = what
        self.draw()

        def work():
            try:
                with open(LOG, "ab") as f:
                    at = f.tell()
                    code = subprocess.run([c.python(), str(ROOT / "windows" / "vn.py"), *args], cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                          env=c.base_env(), creationflags=c.HIDDEN).returncode
                with open(LOG, "rb") as f:
                    f.seek(at)
                    lines = [x.strip() for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
                ok, text = code == 0, "\n".join(lines[-3:])[-400:]
            except OSError as e:
                ok, text = False, str(e)
            self.todo.put((finish, (ok, text)))

        def finish(ok: bool, text: str) -> None:
            self.moving, self.asked = None, 0.0
            self.server.look()
            done(ok, text)
            self.look()
        threading.Thread(target=work, daemon=True).start()

    def start(self) -> None:
        self.failed = None

        def done(ok, text):
            self.misses, self.want_until = 0, time.monotonic() + 60
            if not ok:
                self.want, self.failed = None, "켜지 못했어요"
                self.phone.close()
                message("Voice Notes를 켜지 못했어요", text, False)
        self.run(["start", "--local"], STARTING, done)

    def stop(self) -> None:
        kind, text = self.server.work()
        if kind != "none" and not message(f"지금 {text}이에요. 그래도 끌까요?", "끄면 하던 일이 끊겨요. 이미 저장된 녹음과 글은 남아요.", True):
            return
        self.failed = None

        def done(ok, text):
            if ok:
                self.up, self.misses = False, 2
            else:
                self.failed = "끄지 못했어요"
                message("Voice Notes를 끄지 못했어요", text, False)
        self.run(["stop"], "끄는 중", done)

    def fix_worker(self) -> None:
        def done(ok, text):
            self.unusable = 0
        self.run(["manager", "restart"], "받아쓰기 프로그램을 준비하는 중", done)

    # ---------- 외부 주소 ----------
    def close_tunnel(self) -> None:
        if self.server.work()[0] == "recording" and not message("지금 녹음 중이에요. 외부 주소를 끌까요?", "휴대폰으로 녹음하고 있다면 거기서 끊겨요. 이 PC에서 하는 녹음은 그대로예요.", True):
            return

        def done(ok, text):
            self.last_url = ""
            if not ok:
                message("외부 주소를 끄지 못했어요", text, False)
        self.run(["tunnel", "stop"], "외부 주소를 끄는 중", done)

    def open_tunnel(self) -> None:
        """비밀번호가 없으면 켜지 않고 설정 화면으로 보낸다 (windows/tunnel.py도 한 번 더 막는다)"""
        if not self.server.has_password:
            if message("먼저 비밀번호를 정해 주세요. 설정 화면을 열까요?", "휴대폰은 비밀번호로만 열 수 있어요. 설정 화면에서 정한 뒤 [휴대폰에서 접속]을 다시 눌러 주세요.", True):
                self.open_password()
            return
        self.last_url = ""

        def done(ok, text):
            if self.server.url:
                self.phone.show()
            elif self.server.tunnel_on:
                message("아직 주소를 받지 못했어요", "Cloudflare가 잠시 막았을 수 있어요. 저절로 다시 해 보고, 받으면 QR 창에 나와요.", False)
            else:
                message("외부 주소를 켜지 못했어요", text, False)
        self.run(["tunnel", "start"], "외부 주소를 켜는 중", done)

    def open_password(self) -> None:
        webbrowser.open(PAGE + "#settings-phone")

    def watch_url(self) -> None:
        """켜 둔 동안 주소가 바뀌면 알린다. 직접 끄고 켠 것은 알리지 않는다"""
        now = self.server.ready_url
        if not now:
            if not self.server.tunnel_on:
                self.last_url = ""
            return
        if self.last_url and self.last_url != now and self.moving is None:
            self.phone.changed = True
            self.icon.notify("메뉴의 [휴대폰에서 접속]을 누르면 새 QR이 나와요.", "주소가 바뀌었어요. QR을 다시 찍어 주세요")
        self.last_url = now

    # ---------- 나머지 ----------
    def open_log(self) -> None:
        os.startfile(LOG if LOG.exists() else c.RUN)

    def toggle_login(self) -> None:
        try:
            set_auto(not auto_on())
        except OSError as e:
            message("자동 실행을 바꾸지 못했어요", str(e), False)

    def quit(self) -> None:
        self.icon.stop()
        self.root.destroy()


# ---------- 휴대폰 QR 창 ----------
class Phone:
    """지금 외부 주소를 큰 QR로 보여 주고, 주소가 바뀌면 바로 새로 그린다"""

    def __init__(self, app: App):
        self.app, self.win, self.shown, self.changed, self.copied = app, None, None, False, False

    @property
    def visible(self) -> bool:
        return self.win is not None

    def show(self) -> None:
        import tkinter as tk
        if self.win is None:
            self.win = w = tk.Toplevel(self.app.root)
            w.title("휴대폰에서 접속")
            w.configure(bg="white", padx=28, pady=22)
            w.resizable(False, False)
            w.protocol("WM_DELETE_WINDOW", self.close)
            wide = w.winfo_fpixels("1i") / 96
            font = lambda size, bold=False: ("Malgun Gothic", size, "bold" if bold else "normal")
            text = lambda size, color="#1d1d1f", bold=False: tk.Label(w, bg="white", fg=color, font=font(size, bold), wraplength=int(330 * wide), justify="center")
            self.title, self.notice = text(13, bold=True), text(10, "#c62828", True)
            self.side = int(300 * wide)
            self.qr = tk.Canvas(w, width=self.side, height=self.side, bg="white", highlightthickness=0)
            self.address = tk.Entry(w, font=font(10), justify="center", bd=0, readonlybackground="white", width=44)
            self.button = tk.Button(w, font=font(10), command=self.press, padx=14, pady=4)
            self.note = text(9, "#6e6e73")
        self.shown = None
        self.draw()
        w = self.win
        w.update_idletasks()
        w.geometry(f"+{(w.winfo_screenwidth() - w.winfo_reqwidth()) // 2}+{max(0, (w.winfo_screenheight() - w.winfo_reqheight()) // 3)}")
        w.attributes("-topmost", True)
        w.lift()
        w.focus_force()
        w.after(400, lambda: self.win is w and w.attributes("-topmost", False))

    def close(self) -> None:
        if self.win is not None:
            self.win.destroy()
        self.win, self.changed = None, False

    def _qr(self, url: str) -> None:
        import segno
        rows = [list(r) for r in segno.make(url, error="m").matrix_iter(border=3)]
        k = self.side // len(rows)
        pad = (self.side - k * len(rows)) // 2
        self.qr.delete("all")
        for y, row in enumerate(rows):
            for x, on in enumerate(row):
                if on:
                    self.qr.create_rectangle(pad + x * k, pad + y * k, pad + (x + 1) * k, pad + (y + 1) * k, fill="black", width=0)

    def draw(self) -> None:
        if self.win is None:
            return
        a, s = self.app, self.app.server
        url = s.ready_url
        key = (url, s.url, s.url_open, 0 if url else s.url_sec, s.tunnel_on, s.has_password, a.up, a.moving, a.want, a.state, self.changed, self.copied)
        if key == self.shown:
            return
        self.shown = key
        notice = button = ""
        if url:
            title, button = "휴대폰 카메라로 찍어 주세요", "복사했어요" if self.copied else "주소 복사"
            note = "비밀번호를 넣어야 열려요. 녹음하려면 Chrome이나 Safari로 열어 주세요.\n\n녹음하는 동안 휴대폰 화면을 켜 두고, PC 덮개는 닫지 마세요."
            notice = ("아직 안 열릴 수 있어요. 안 열리면 1~2분 뒤에 다시 찍어 주세요." if not s.url_open else
                      "주소가 바뀌었어요. QR을 다시 찍어 주세요." if self.changed else "")
        elif s.url:
            title, note = f"주소를 준비하고 있어요 ({s.url_sec}초)", "보통 1~2분 안에 열려요. 열리는 것을 확인하면 여기에 QR이 나와요."
        elif s.tunnel_on or a.moving or a.want:
            title, note = "새 주소를 받는 중이에요" if not a.moving and s.tunnel_on else a.state[1], "준비되면 여기에 QR이 나와요."
        elif not a.up:
            title, note = "Voice Notes가 꺼져 있어요", "메뉴에서 [휴대폰에서 접속]을 눌러 주세요."
        elif s.has_password:
            title, button, note = "외부 주소가 꺼져 있어요", "외부 주소 켜기", "켜면 비밀번호를 아는 사람만 어디서든 열 수 있어요. 켤 때마다 주소가 바뀌어요."
        else:
            title, button, note = "먼저 비밀번호를 정해 주세요", "비밀번호 정하러 가기", "비밀번호가 없으면 외부 주소를 켤 수 없어요."
        self.title["text"], self.notice["text"], self.button["text"], self.note["text"] = title, notice, button, note
        self.button["state"] = "disabled" if a.moving else "normal"
        self.address["state"] = "normal"
        self.address.delete(0, "end")
        self.address.insert(0, url)
        self.address["state"] = "readonly"
        if url:
            self._qr(url)
        for x, on in ((self.title, True), (self.notice, notice), (self.qr, url), (self.address, url), (self.button, button), (self.note, True)):
            x.pack_forget()
            if on:
                x.pack(pady=5)

    def press(self) -> None:
        a = self.app
        if a.server.url:
            a.root.clipboard_clear()
            a.root.clipboard_append(a.server.url)
            self.copied = True
            self.draw()

            def back():
                self.copied = False
                self.draw()
            a.root.after(2000, back)
        elif a.server.has_password:
            a.open_tunnel()
        else:
            a.open_password()


# ---------- 시작 ----------
def check() -> None:
    """창과 아이콘을 만들어 보고 바로 끝낸다 (GitHub Actions)"""
    import tkinter as tk

    from windows.icon import MARKS, draw
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    for m in MARKS:
        assert draw(m).getbbox(), m
    names = [str(x.text) for x in app.items()]
    assert "웹페이지 열기" in names and "휴대폰에서 접속" in names, names
    app.server.url, app.server.url_open, app.server.look = "https://example-only.trycloudflare.com", True, lambda: None
    app.phone.show()
    root.update()
    assert len(app.phone.qr.find_all()) > 200, "QR이 그려지지 않음"
    app.icon.run_detached()
    time.sleep(1.5)
    app.icon._update_menu()
    assert app.icon._menu_handle, "메뉴가 만들어지지 않음"
    print("트레이 아이콘:", "보임" if app.icon.visible else "이 PC에는 작업 표시줄이 없어 확인 못 함")
    app.icon.stop()
    before = auto_on()
    set_auto(True)
    assert auto_on()
    set_auto(before)
    app.keep_awake()
    root.destroy()
    print("트레이 앱 확인됨")


def main() -> None:
    import ctypes
    import tkinter as tk
    c.RUN.mkdir(parents=True, exist_ok=True)
    ctypes.windll.kernel32.CreateMutexW.restype = ctypes.c_void_p
    main.lock = ctypes.windll.kernel32.CreateMutexW(None, False, LOCK)  # 끝날 때까지 쥐고 있는다
    if ctypes.windll.kernel32.GetLastError() == 183:  # 이미 떠 있다
        SHOW.touch()
        return
    SHOW.unlink(missing_ok=True)
    if LOG.exists() and LOG.stat().st_size > 1_000_000:
        LOG.unlink()
    root = tk.Tk()
    root.withdraw()
    root.iconbitmap(default=str(ROOT / "windows" / "icon.ico"))
    app = App(root)
    app.icon.run_detached()
    root.after(0, app.pump)
    root.after(100, app.tick)
    if "--open" in sys.argv:
        root.after(200, app.use_pc)
    root.mainloop()


if __name__ == "__main__":
    if sys.stdout is None:  # pythonw에는 화면이 없다
        c.RUN.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(c.RUN / "tray-error.log", "a", encoding="utf-8", buffering=1)
    if c.WIN:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 창 글자가 흐리지 않게
        except (AttributeError, OSError):
            pass
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VoiceNotes.Tray")
    check() if "--check" in sys.argv else main()
