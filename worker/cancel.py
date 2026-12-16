"""정밀 처리(받아쓰기·화자 나누기)를 도중에 멈추기.

GPU 작업은 전용 스레드 하나에서 돌고 파이썬 스레드는 밖에서 끊을 수 없다. 그래서 일을 잘게 나눈 자리(Whisper가 30초 창 하나를 풀 때마다,
VAD 1초마다, 목소리 창 하나마다)에서 check()를 불러, 멈추라고 한 작업이면 Cancelled로 빠져나온다. 실시간 작업은 이름(job)이 없어 멈추지 않는다.
"""
import threading
import time

from mlx_whisper.whisper import Whisper

_lock = threading.Lock()
_stopped: dict[str, float] = {}  # 멈추라고 한 작업. 아직 시작하지 않은 것도 돌지 않게 잠시 기억한다
_now = threading.local()         # 이 스레드가 지금 하는 작업


class Cancelled(Exception):
    pass


def stop(job: str) -> None:
    now = time.time()
    with _lock:
        for k in [k for k, at in _stopped.items() if now - at > 7200]:
            _stopped.pop(k)
        _stopped[job] = now


def stopped(job: str) -> bool:
    return bool(job) and job in _stopped


def check() -> None:
    if stopped(getattr(_now, "job", "")):
        raise Cancelled


def run(job: str, fn, *args):
    """fn을 이 이름의 작업으로 돌린다"""
    _now.job = job
    try:
        check()
        return fn(*args)
    finally:
        _now.job = ""


_decode = Whisper.decode


def _decode_checked(self, *args, **kw):
    check()
    return _decode(self, *args, **kw)


Whisper.decode = _decode_checked
