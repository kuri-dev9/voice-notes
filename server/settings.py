"""설정 화면에서 고른 값 (data/settings.json). 여기 있으면 .env보다 먼저 쓰고, 없으면 .env 값을 쓴다.

읽을 때마다 파일을 보므로 다시 시작하지 않아도 다음 작업부터 적용된다. 요약은 시작할 때 순위(Engine 목록)를 정해 끝까지 쓰고, 번역은 녹음을
시작할 때 값을 읽으므로 돌고 있는 일은 바뀌지 않는다. 키나 로그인 정보는 저장하지 않는다.
{"ollama_url", "summary_order": [{"backend": ollama|claude|codex|anthropic, "model"}] (요약에 쓸 AI의 순위), "summary_model"(용어집이 쓰는 Ollama 모델), "translate_model",
 예전 설정: "summary_backend", "claude_model", "codex_model" (summary_order가 없을 때만 1순위로 읽고, 순위를 저장할 때 지운다),
 "notes_stt", "translate_stt": apple|whisper (녹음 중·실시간 번역의 받아쓰기에서 먼저 쓸 것),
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

from server.words import WINDOWS, here

FILE = Path(os.environ.get("DATA_DIR", "/app/data")) / "settings.json"
ENV_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/")
ENV_OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
ENV_TRANSLATE_MODEL = os.environ.get("TRANSLATE_OLLAMA_MODEL", ENV_OLLAMA_MODEL)
ENV_SUMMARY = os.environ.get("SUMMARY_BACKEND", "auto").lower()
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
CLI = {"claude": {"name": "Claude", "company": "Anthropic"}, "codex": {"name": "Codex", "company": "OpenAI"}}
THIS_MAC = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
ORDER_MAX = 3
ENV_STT = {"notes": os.environ.get("NOTES_STT_ENGINE", "auto").lower(), "translate": os.environ.get("STT_ENGINE", "auto").lower()}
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
    """요약에 쓸 모델 하나. 시작할 때 순위대로 만들어 두고 끝까지 그 값으로 한다"""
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
    def name(self) -> str:
        """"○○가 안 돼서"처럼 짧게 부를 이름"""
        if self.backend == "ollama":
            return self.model
        return " ".join(x for x in (CLI[self.backend]["name"] if self.backend in CLI else "Claude API", self.model if self.backend in CLI else "") if x)

    @property
    def label(self) -> str:
        """버튼 옆에 보일 이름"""
        if self.backend == "ollama":
            where = here("이 맥") if is_this_mac(self.url) else f"다른 컴퓨터 {urlsplit(self.url).hostname}"
            return f"{where} · {self.model}"
        name = CLI[self.backend]["name"] if self.backend in CLI else "Claude API"
        return f"{name} · {self.model or '기본 모델'}"

    def public(self) -> dict:
        return {"backend": self.backend, "model": self.model, "name": self.name, "label": self.label, "company": self.company,
                "remote": self.backend == "ollama" and not is_this_mac(self.url)}


def local_engine() -> Engine:
    """용어집 등 늘 Ollama로 하는 일의 모델: 요약 순위에 든 첫 Ollama 모델, 없으면 마지막으로 고른 것"""
    d = load()
    first = next((x["model"] for x in _saved_order(d) if x["backend"] == "ollama"), None)
    return Engine("ollama", first or d.get("summary_model") or ENV_OLLAMA_MODEL, ollama_url())


def _env_claude() -> bool:
    """.env의 키로 Claude API를 쓰게 해 두었나"""
    return ENV_SUMMARY in ("anthropic", "auto") and bool(os.environ.get("ANTHROPIC_API_KEY"))


def _saved_order(d: dict) -> list[dict]:
    """저장한 순위에서 지금 쓸 수 있게 해 둔 것만 (연결을 끊은 것은 뺀다)"""
    out, linked = [], d.get("connected") or {}
    for x in d.get("summary_order") or []:
        b, m = x.get("backend"), x.get("model") or ""
        if (bool(m) if b == "ollama" else bool(linked.get(b)) if b in CLI else b == "anthropic" and _env_claude()) and {"backend": b, "model": m} not in out:
            out.append({"backend": b, "model": m})
    return out[:ORDER_MAX]


def summary_order() -> list[dict]:
    """요약에 쓸 AI의 순위 [{backend, model}]. 여기 없는 곳으로는 회의 글을 보내지 않는다. 비었으면 요약하지 않는다"""
    d = load()
    local = {"backend": "ollama", "model": local_engine().model}
    if "summary_order" in d:
        return _saved_order(d) or [local]
    pick = d.get("summary_backend")  # 순위가 없던 때의 설정
    if pick in CLI and (d.get("connected") or {}).get(pick):
        return [{"backend": pick, "model": d.get(pick + "_model") or ""}]
    if pick == "ollama" or pick in CLI:  # 연결을 끊었으면 이 맥으로만
        return [local]
    if ENV_SUMMARY == "off":
        return []
    if _env_claude():
        return [{"backend": "anthropic", "model": ANTHROPIC_MODEL}]
    return [] if ENV_SUMMARY == "anthropic" else [local]


def save_order(order: list[dict], **fields) -> None:
    """순위를 저장한다. 순위에서 Ollama를 모두 빼도 용어집이 쓰던 모델은 그대로 둔다"""
    first = next((x["model"] for x in order if x["backend"] == "ollama"), None) or local_engine().model
    update(summary_order=order, summary_model=first if first != ENV_OLLAMA_MODEL else None, summary_backend=None, claude_model=None, codex_model=None, **fields)


def engines(order: list[dict] | None = None) -> list[Engine]:
    """순위대로 만든 Engine들. [중지]는 하나를 같이 쓴다"""
    stop = threading.Event()
    return [Engine(x["backend"], x["model"], ollama_url() if x["backend"] == "ollama" else "", stop=stop) for x in (summary_order() if order is None else order)]


def summary_engine() -> Engine | None:
    """1순위. None이면 요약하지 않는다"""
    return next(iter(engines()), None)


def stt_engine(kind: str) -> str:
    """실시간 받아쓰기 엔진: auto·apple(Apple 먼저, 안 되면 Whisper) | whisper(Whisper만). kind: notes(일반 녹음) | translate(실시간 번역).
    화면에서 고른 적이 없으면 .env. 녹음을 시작할 때만 읽으므로 하고 있는 녹음은 바뀌지 않는다"""
    return "whisper" if WINDOWS else load().get(kind + "_stt") or ENV_STT[kind]


def translate_model() -> str:
    return load().get("translate_model") or ENV_TRANSLATE_MODEL
