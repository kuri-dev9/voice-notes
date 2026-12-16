"""Ollama /api/chat 한 번 부르기. 부른 쪽이 연결을 끊으면(녹음 종료) Ollama와의 연결도 바로 끊는다.

Ollama는 연결이 끊기면 하던 글 만들기를 멈추고 GPU를 놓는다. requests는 답을 기다리는 동안 밖에서 끊을 수 없어 소켓을 직접 쥔다.
"""
import asyncio
import http.client
import json
import socket
import time
from urllib.parse import urlsplit


class Call:
    def __init__(self, base: str, payload: dict):
        u = urlsplit(base)
        kind = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        self.conn = kind(u.hostname, u.port, timeout=5)
        self.body = json.dumps({**payload, "stream": False}).encode()
        self.sock: socket.socket | None = None
        self.gone = False

    def run(self) -> tuple[int, str, float]:
        """(HTTP 상태, 답, 걸린 초). 끊겼으면 OSError나 HTTPException"""
        t0 = time.perf_counter()
        try:
            if not self.gone:
                self.conn.connect()
                self.sock = self.conn.sock
                self.sock.settimeout(120)
            if self.gone:  # 차례를 기다리거나 연결하는 동안 끊겼다
                raise ConnectionAbortedError("부른 쪽이 끊었다")
            self.conn.request("POST", "/api/chat", self.body, {"Content-Type": "application/json"})
            r = self.conn.getresponse()
            return r.status, r.read().decode("utf-8", "replace"), time.perf_counter() - t0
        finally:
            self.conn.close()

    def cancel(self) -> None:
        self.gone = True
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:  # 이미 끝났다
                pass


async def follow(call: Call, fut: asyncio.Future, request) -> tuple[int, str, float] | None:
    """fut(call.run)가 끝나기를 기다린다. 그사이 부른 쪽이 끊으면 멈추고 None"""
    while not (await asyncio.wait({fut}, timeout=0.2))[0]:
        if await request.is_disconnected():
            call.cancel()
            await asyncio.wait({fut})
            fut.cancelled() or fut.exception()
            return None
    return fut.result()
