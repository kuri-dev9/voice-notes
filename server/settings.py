"""설정 화면에서 고른 값 (data/settings.json). 여기 있으면 .env보다 먼저 쓰고, 없으면 .env 값을 쓴다.

읽을 때마다 파일을 보므로 다시 시작하지 않아도 다음 작업부터 적용된다. 요약은 시작할 때 Engine 하나를 만들어 끝까지 쓰고, 번역은 녹음을
시작할 때 값을 읽으므로 돌고 있는 일은 바뀌지 않는다. 키나 로그인 정보는 저장하지 않는다.
{"ollama_url", "summary_backend": ollama|claude|codex, "summary_model", "translate_model", "claude_model", "codex_model",
 "worker_auto": false(받아쓰기 프로그램을 직접 켜고 끈다. 없으면 쓸 때만 켠다), "connected": {"claude": true}, "consent": {"claude": 동의한 시각}}
"""
import asyncio
import json
import os
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

FILE = Path(os.environ.get("DATA_DIR", "/app/data")) / "settings.json"
ENV_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/")
ENV_OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
ENV_TRANSLATE_MODEL = os.environ.get("TRANSLATE_OLLAMA_MODEL", ENV_OLLAMA_MODEL)
ENV_SUMMARY = os.environ.get("SUMMARY_BACKEND", "auto").lower()
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
CLI = {"claude": {"name": "Claude", "company": "Anthropic"}, "codex": {"name": "Codex", "company": "OpenAI"}}
THIS_MAC = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
_lock = threading.Lock()


def load() -> dict:
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def update(**fields) -> dict:
    """값이 None이면 지운다 (그러면 .env 값으로 돌아간다)"""
    with _lock:
        d = load()
        for k, v in fields.items():
            if v is None:
                d.pop(k, None)
            else:
                d[k] = v
        tmp = FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(FILE)
        return d


def reset() -> None:
    with _lock:
        FILE.unlink(missing_ok=True)


# ---------- Ollama 주소 ----------
def parse_url(text: str) -> str:
    """사용자가 적은 주소를 http://이름:포트 꼴로. 잘못된 주소면 ValueError"""
    text = text.strip().rstrip("/")
    u = urlsplit(text if "://" in text else "http://" + text)
    try:
        port = u.port or 11434
    except ValueError:
        port = 0
    if u.scheme not in ("http", "https") or u.username or u.password or u.path or u.query or u.fragment or not port \
            or not re.fullmatch(r"[A-Za-z0-9.\-]{1,200}|[0-9a-fA-F:]{2,45}", u.hostname or ""):
        raise ValueError("주소는 http://localhost:11434 처럼 적어 주세요")
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{u.scheme}://{host}:{port}"


def is_this_mac(url: str) -> bool:
    return (urlsplit(url).hostname or "") in THIS_MAC


def _at(url: str, host: str) -> str:
    """이 맥을 가리키는 주소의 이름만 부르는 쪽에 맞춘다 (컨테이너는 host.docker.internal, 워커는 127.0.0.1)"""
    u = urlsplit(url)
    return f"{u.scheme}://{host}:{u.port or 11434}" if is_this_mac(url) else url


def ollama_url() -> str:
    """서버(컨테이너)가 부를 주소"""
    saved = load().get("ollama_url")
    local = urlsplit(ENV_OLLAMA_URL).hostname if is_this_mac(ENV_OLLAMA_URL) else "host.docker.internal"
    return _at(saved, local) if saved else ENV_OLLAMA_URL


def worker_ollama_url() -> str | None:
    """번역은 워커를 거쳐 Ollama를 부른다. 바꾸지 않았으면 None (워커의 기본값)"""
    saved = load().get("ollama_url")
    return _at(saved, "127.0.0.1") if saved else None


def shown_url() -> str:
    return load().get("ollama_url") or _at(ENV_OLLAMA_URL, "localhost")


# ---------- 요약에 쓸 모델 ----------
class Stopped(RuntimeError):
    """사용자가 [중지]를 눌렀다 (오류가 아니다)"""


def stoppable(make, stop: threading.Event):
    """make()가 주는 요청(코루틴)을 기다리다가, stop이 켜지면 연결을 끊고 Stopped를 낸다. Ollama는 연결이 끊기면 그 요청만 그만둔다"""
    async def run():
        task = asyncio.ensure_future(make())
        while not task.done():
            if stop.is_set():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise Stopped
            await asyncio.wait({task}, timeout=0.2)
        return task.result()
    return asyncio.run(run())


@dataclass
class Engine:
    """요약 한 번에 쓸 모델. 시작할 때 만들어 끝까지 이 값으로 한다"""
    backend: str            # ollama | anthropic(.env 키) | claude | codex (이 맥의 명령)
    model: str = ""         # claude·codex는 빈 값이면 그 프로그램의 기본 모델
    url: str = ""
    used: str = ""          # 실제로 쓴 모델 (답에 적혀 있을 때)
    job: str = field(default_factory=lambda: uuid.uuid4().hex)
    stop: threading.Event = field(default_factory=threading.Event)

    @property
    def company(self) -> str | None:
        """회의 글을 받는 회사. 이 맥(또는 사용자가 정한 Ollama 주소)이면 None"""
        return "Anthropic" if self.backend == "anthropic" else CLI[self.backend]["company"] if self.backend in CLI else None

    @property
    def label(self) -> str:
        """버튼 옆에 보일 이름"""
        if self.backend == "ollama":
            where = "이 맥" if is_this_mac(self.url) else f"다른 컴퓨터 {urlsplit(self.url).hostname}"
            return f"{where} · {self.model}"
        name = CLI[self.backend]["name"] if self.backend in CLI else "Claude API"
        return f"{name} · {self.model or '기본 모델'}"

    def public(self) -> dict:
        return {"backend": self.backend, "label": self.label, "company": self.company,
                "remote": self.backend == "ollama" and not is_this_mac(self.url)}


def local_engine() -> Engine:
    return Engine("ollama", load().get("summary_model") or ENV_OLLAMA_MODEL, ollama_url())


def summary_engine() -> Engine | None:
    """지금 설정의 요약 모델. None이면 요약하지 않는다"""
    d = load()
    pick = d.get("summary_backend")
    if pick in CLI and (d.get("connected") or {}).get(pick):
        return Engine(pick, d.get(pick + "_model") or "")
    if pick == "ollama" or pick in CLI:  # 연결을 끊었으면 이 맥으로만
        return local_engine()
    if ENV_SUMMARY == "off":
        return None
    if ENV_SUMMARY in ("anthropic", "auto") and os.environ.get("ANTHROPIC_API_KEY"):
        return Engine("anthropic", ANTHROPIC_MODEL)
    return None if ENV_SUMMARY == "anthropic" else local_engine()


def translate_model() -> str:
    return load().get("translate_model") or ENV_TRANSLATE_MODEL
