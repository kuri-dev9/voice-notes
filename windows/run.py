"""서버·워커·관리 프로그램·터널 감시를 하나씩 돌린다: python -m windows.run server|worker|manager|watch  (windows/vn.py가 부른다)

시작하면 자기 번호를 data/run/<이름>.pid에 적고, data/run/<이름>.stop이 생기면 하던 요청을 마치고 스스로 끝낸다
(Windows에는 다른 프로그램에 "끝내 달라"고 보내는 신호가 없다).
"""
import mimetypes
import os
import sys
import threading
import time
from pathlib import Path

from windows import common as c


def patient(fn):
    """Windows에서는 누가 읽고 있는 파일을 바꾸거나 지울 수 없다. 잠깐이면 풀리므로 조금 기다려 다시 한다"""
    def again(*args, **kw):
        for i in range(12):
            try:
                return fn(*args, **kw)
            except PermissionError:
                if i == 11:
                    raise
                time.sleep(0.02 * (i + 1))
    return again


def on_stop(name: str, fn) -> None:
    def look():
        while not c.stop_file(name).exists():
            time.sleep(0.25)
        fn()
    threading.Thread(target=look, name="stop", daemon=True).start()


def web(name: str, app: str, port: int) -> None:
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, timeout_graceful_shutdown=6))

    def stop():
        server.should_exit = True
    on_stop(name, stop)
    server.run()
    if not server.started:
        sys.exit(f"포트 {port}을 열지 못했어요. 다른 프로그램이 쓰고 있을 수 있어요")


def main(name: str) -> None:
    if name not in c.ROLES:
        sys.exit("사용법: python -m windows.run server|worker|manager|watch")
    os.chdir(c.ROOT)  # 모델을 여기서부터의 경로로 연다 (worker/paths.py)
    if c.alive(name):
        print(f"{name} 이미 실행 중", flush=True)
        return
    Path.replace, Path.unlink = patient(Path.replace), patient(Path.unlink)
    c.keep_pid(name, os.getpid())
    if name == "server":
        from windows import pages
        for old in pages.build(c.ROOT / "public", c.DATA / "cache" / "public"):
            print(f"화면 글을 바꾸지 못함: {old[:60]}", flush=True)
        # 다른 프로그램이 레지스트리에서 .js를 text/plain으로 바꿔 두면 화면이 돌지 않는다
        for ext, kind in ((".js", "text/javascript"), (".svg", "image/svg+xml"), (".html", "text/html"), (".png", "image/png")):
            mimetypes.add_type(kind, ext)
        web(name, "server.app:app", c.PORT)
    elif name == "worker":
        web(name, "worker.app:app", c.WORKER_PORT)
    elif name == "manager":
        from windows import manager
        manager.serve(lambda stop: on_stop(name, stop))
    else:
        from windows import tunnel
        ended = threading.Event()
        on_stop(name, ended.set)
        tunnel.watch(ended)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) == 2 else "")
