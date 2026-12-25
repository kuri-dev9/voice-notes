"""설정 화면의 [켜기]·[끄기] (맥의 manager.py를 그대로 쓰고, 프로세스 확인과 부르는 명령만 Windows 것으로 바꾼다)."""
import sys

import manager as m

from windows import common as c


class Server(m.ThreadingHTTPServer):
    allow_reuse_address = False  # Windows에서 켜면 다른 프로그램이 같은 포트를 함께 열 수 있다


def serve(on_stop) -> None:
    m.alive = c.alive
    m.VN = [c.python(), str(c.ROOT / "windows" / "vn.py")]
    m.KEY = m.key()
    c.private(m.KEY_FILE)
    try:
        server = Server(("127.0.0.1", m.PORT), m.Handler)
    except OSError as e:
        sys.exit(f"관리 프로그램을 켜지 못했어요 (포트 {m.PORT}): {e}")
    on_stop(server.shutdown)
    server.serve_forever()
