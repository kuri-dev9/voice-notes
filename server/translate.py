"""실시간 번역. 확정된 발화를 직전 몇 문장·용어집과 함께 보내 반대 언어로 옮긴다.

TRANSLATE_BACKEND: ollama(기본, 이 Mac의 gemma4) | claude | openai | off
- 백엔드는 translate(text, src, dst, context, terms) 하나만 맞추면 된다.
- ollama는 워커 /llm을 거친다 (GPU_QUEUE면 워커 GPU 큐에서 실시간 받아쓰기 다음 차례로).
- claude / openai: 기본은 꺼져 있고, 고르고 키(ANTHROPIC_API_KEY / OPENAI_API_KEY)가 있을 때만 쓴다. 보내는 것은 받아쓴 글
  한 문장과 직전 몇 줄(원문), 용어집 용어뿐이다 (소리는 절대 보내지 않는다). 번역은 흘려 받아 화면에 바로 보여 주고,
  오류가 나거나 첫 글자가 CLOUD_FIRST_SEC 안에 안 오면 이 Mac의 gemma로 번역한다.
"""
import asyncio
import json
import os
import time

import httpx

from server import fix_guard, power, settings

BACKEND = os.environ.get("TRANSLATE_BACKEND", "ollama").lower()
# 번역 녹음 중에는 모델을 내리지 않게 넉넉히. 녹음이 끝나면 바로 내리고(server/power.py), 그 요청이 실패하면 이만큼 뒤에 내려간다
OLLAMA_KEEP_ALIVE = os.environ.get("TRANSLATE_KEEP_ALIVE", "5m")
# 워커 GPU 큐를 거칠지. 거치면 번역 하나(2~3초)가 도는 동안 실시간 받아쓰기가 기다려야 해서(큐는 돌고 있는 작업을 끊지
# 못한다) 3분 시험에서 틱이 76번 → 28~36번으로 줄고 확정도 늦었다. 0이면 Whisper와 GPU를 동시에 나눠 쓴다
GPU_QUEUE = os.environ.get("TRANSLATE_GPU_QUEUE", "0") != "0"
# 클라우드 번역 (기본 꺼짐). 모델은 가장 빠른 것
CLAUDE_MODEL = os.environ.get("TRANSLATE_CLAUDE_MODEL", "claude-haiku-5-5")
OPENAI_MODEL = os.environ.get("TRANSLATE_OPENAI_MODEL", "gpt-5-mini")
OPENAI_URL = os.environ.get("TRANSLATE_OPENAI_URL", "https://api.openai.com/v1/chat/completions")
CLOUD_FIRST_SEC = float(os.environ.get("TRANSLATE_CLOUD_FIRST_SEC", "1.5"))  # 첫 글자가 이 안에 안 오면 gemma로
CLOUD_TOTAL_SEC = 10.0                                                     # 한 문장 번역 전체 제한
CONTEXT_LINES = 3   # 같이 보내는 직전 문장 수
MAX_TERMS = 40      # 같이 보내는 용어집 용어 수 (프롬프트가 길어지면 매번 느려진다)

LANG_NAMES = {"ko": "Korean", "en": "English", "ja": "Japanese", "zh": "Chinese"}

# 시스템 프롬프트(용어집 포함)는 번역 방향과 상관없이 녹음 내내 똑같이 둔다. Ollama가 앞부분이 같은 프롬프트의 계산을
# 다시 쓰므로, 방향이 바뀔 때마다 시스템 프롬프트가 달라지던 때보다 프롬프트 읽기가 0.7~2.4초 → 0.4~0.7초로 줄었다
SYSTEM = """You are a live interpreter for a face-to-face meeting between {a} and {b} speakers.
Each request gives the previous lines for context and one utterance to translate, with the target language.
- The utterance is speech recognition output and may contain small errors or be cut off. Translate the intended meaning naturally and briefly, and do not add anything that was not said.
- Keep names, numbers and product terms. Use the glossary spelling when a term appears.
- Output only the translation, with no quotes, notes or explanations.{polite}{glossary}"""


# 받아쓰기 보정 + 번역을 한 번에 (Apple 받아쓰기일 때). 따로 보정만 하면 한국어 CER이 8.3 → 10.3%로 오히려 나빠졌고
# ("목요일"→"금요일", 짧은 조각 지어내기), 보정+번역을 한 번에 하고 소리가 비슷한 바꿈만 받아들이면(guard) 31차례 중
# 나빠진 차례 0, 나아진 차례 6 (한국어 8.3 → 7.2%, 영어 WER 15.4 → 13.7%) (bench/scripts/llm_fix.py).
# 고친 글 전체를 다시 쓰게 하면 출력이 두 배라 번역만 할 때보다 2초쯤 늦어서, 고칠 단어 목록만 받는다 (중앙 3.2 → 2.5초)
FIX_SYSTEM = """You are a live interpreter for a face-to-face meeting between {a} and {b} speakers.
Each request gives the previous lines for context and one utterance from speech recognition, with the target language.
1. Find words in the utterance that were clearly misheard (sound-alike mistakes, names, technical terms, glossary terms, numbers). If unsure, leave them.
2. Translate the utterance, with those words corrected, naturally and briefly into the target language, without adding anything that was not said. Keep names, numbers and product terms.
Answer as JSON: {{"fixes": [["<misheard word as written>", "<correct word>"]], "translation": "<translation>"}}. Use an empty list when nothing is misheard.{polite}{glossary}"""
# 일본어가 들어간 회의: 비즈니스 회의라 정중체를 지킨다. 한·영 프롬프트는 그대로 두려고 일본어 쌍에만 붙인다
POLITE_JA = """
- This is a business meeting. Into Japanese, always use polite です/ます style (丁寧語), never plain or casual forms. Into Korean, use polite 존댓말 (-요/-습니다)."""
class TranslateError(RuntimeError):
    pass


class OllamaBackend:
    name = "ollama"

    def __init__(self, worker_url: str):
        self.worker_url = worker_url.rstrip("/")
        self.model, self.url = settings.translate_model(), settings.worker_ollama_url()  # 이 녹음이 끝날 때까지 이 값으로
        self.home = settings.ollama_url()  # 같은 Ollama를 서버에서 부를 주소 (다 쓰고 내릴 때)
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5))

    def _messages(self, text: str, src: str, dst: str, context: list[dict], terms: list[str]) -> list[dict]:
        a, b = sorted([LANG_NAMES.get(src, src), LANG_NAMES.get(dst, dst)])  # 방향과 상관없이 같은 순서
        sys_prompt = SYSTEM.format(a=a, b=b, polite=POLITE_JA if "Japanese" in (a, b) else "", glossary=("\nGlossary: " + ", ".join(terms[:MAX_TERMS])) if terms else "")
        parts = []
        if context:  # 직전 문장은 원문만 (번역까지 넣으면 프롬프트가 길어져 매번 느려진다)
            parts.append("Previous lines:\n" + "\n".join(f"[{c['speaker']}] {c['text']}" for c in context))
        parts.append(f"Translate into {LANG_NAMES.get(dst, dst)}:\n{text}")
        return [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "\n\n".join(parts)}]

    def _fix_messages(self, text: str, src: str, dst: str, context: list[dict], terms: list[str]) -> list[dict]:
        a, b = sorted([LANG_NAMES.get(src, src), LANG_NAMES.get(dst, dst)])
        sys_prompt = FIX_SYSTEM.format(a=a, b=b, polite=POLITE_JA if "Japanese" in (a, b) else "", glossary=("\nGlossary: " + ", ".join(terms[:MAX_TERMS])) if terms else "")
        parts = []
        if context:
            parts.append("Previous lines:\n" + "\n".join(f"[{c['speaker']}] {c['text']}" for c in context))
        parts.append(f"Target language: {LANG_NAMES.get(dst, dst)}\nUtterance:\n{text}")
        return [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "\n\n".join(parts)}]

    async def translate(self, text: str, src: str, dst: str, context: list[dict], terms: list[str],
                        fix: bool = False, on_text=None) -> tuple[str, dict]:
        """fix: 받아쓰기 보정도 같이 (짧은 조각이면 번역만). info에 fixed(받아들인 원문)·fix([[원래, 고친 것]])가 붙는다.
        on_text: 흘려 받는 백엔드만 쓴다 (여기서는 한 번에 받으므로 부르지 않는다)"""
        fix = fix and len(fix_guard.letters(text)) >= fix_guard.MIN_CHARS
        msgs = self._fix_messages(text, src, dst, context, terms) if fix else self._messages(text, src, dst, context, terms)
        payload = {"model": self.model, "messages": msgs, "think": False,
                   "keep_alive": OLLAMA_KEEP_ALIVE, "options": {"temperature": 0.2, "num_predict": 384 if fix else 256}}
        if fix:
            payload["format"] = "json"
        t0 = time.perf_counter()
        power.ollama_used(self.home, self.model)
        try:
            r = await self.http.post(f"{self.worker_url}/llm", json={"payload": payload, "priority": "batch", "queue": GPU_QUEUE, "url": self.url})
        except httpx.HTTPError as e:
            raise TranslateError(f"워커에 연결할 수 없어요: {e}") from e
        if r.status_code != 200:
            raise TranslateError(r.text[:200])
        d = r.json()
        out = (d.get("message") or {}).get("content", "").strip()
        timing = d.get("_timing") or {}
        info = {"sec": round(time.perf_counter() - t0, 3), "wait": timing.get("wait"), "run": timing.get("run"),
                "in_tokens": d.get("prompt_eval_count"), "out_tokens": d.get("eval_count")}
        if fix:
            try:
                j = json.loads(out)
                out = str(j.get("translation") or "").strip()
                info["fixed"], info["fix"] = fix_guard.apply(text, j.get("fixes"))
            except (ValueError, AttributeError):
                info["fix_error"] = True  # JSON이 아니면 통째로 번역으로 본다
        return out.strip('"').strip(), info

    async def warmup(self) -> None:
        """녹음을 시작할 때 모델을 미리 올린다 (처음 한 번은 올리는 데 5초쯤 걸린다)"""
        power.ollama_used(self.home, self.model)
        try:
            await self.http.post(f"{self.worker_url}/llm", json={"payload": {
                "model": self.model, "messages": [{"role": "user", "content": "hi"}], "think": False,
                "keep_alive": OLLAMA_KEEP_ALIVE, "options": {"num_predict": 1}}, "priority": "batch", "queue": GPU_QUEUE, "url": self.url})
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        await self.http.aclose()


class CloudBackend:
    """클라우드 번역 (Claude / OpenAI). 받아쓴 글만 보내고, 흘려 받은 번역을 on_text로 넘긴다.
    실패하거나 첫 글자가 CLOUD_FIRST_SEC 안에 안 오면 이 Mac의 gemma(OllamaBackend)로 번역한다"""
    name = "cloud"
    key_env = ""

    def __init__(self, worker_url: str, client=None):
        self.local = OllamaBackend(worker_url)
        self.client = client  # 시험용으로 가짜 응답을 내는 클라이언트를 넣을 수 있다
        self.off_reason: str | None = None  # 키가 틀리는 등 다시 해도 안 될 오류: 이번 녹음은 gemma로만

    def _messages(self, text, src, dst, context, terms) -> tuple[str, list[dict]]:
        msgs = self.local._messages(text, src, dst, context, terms)
        return msgs[0]["content"], msgs[1:]

    async def _stream(self, system: str, msgs: list[dict]):
        """번역 글 조각을 하나씩 낸다"""
        raise NotImplementedError
        yield ""

    async def translate(self, text: str, src: str, dst: str, context: list[dict], terms: list[str],
                        fix: bool = False, on_text=None) -> tuple[str, dict]:
        if self.off_reason is None:
            t0 = time.perf_counter()
            system, msgs = self._messages(text, src, dst, context, terms)
            it = self._stream(system, msgs).__aiter__()
            out, first = "", None
            try:
                async with asyncio.timeout(CLOUD_TOTAL_SEC):
                    # 첫 조각만 CLOUD_FIRST_SEC로 따로 기다린다 (느리면 바로 gemma로)
                    part = await asyncio.wait_for(it.__anext__(), CLOUD_FIRST_SEC)
                    first = round(time.perf_counter() - t0, 3)
                    while True:
                        out += part
                        if on_text:
                            on_text(out.strip())
                        try:
                            part = await it.__anext__()
                        except StopAsyncIteration:
                            break
                return out.strip().strip('"').strip(), {"sec": round(time.perf_counter() - t0, 3), "first": first,
                                                        "backend": self.name}
            except StopAsyncIteration:
                err = "빈 응답"
            except (asyncio.TimeoutError, TimeoutError):
                err = "첫 글자가 늦음" if first is None else "응답이 늦음"
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:120]}"
                if _fatal(e):
                    self.off_reason = err
            finally:
                aclose = getattr(it, "aclose", None)
                if aclose:
                    try:
                        await aclose()
                    except Exception:
                        pass
            print(f"[voice-notes] {self.name} 번역 실패, 이 Mac의 gemma로 번역합니다: {err}")
        else:
            err = self.off_reason
        out, info = await self.local.translate(text, src, dst, context, terms, fix=fix)
        info["fallback"] = err
        return out, info

    async def warmup(self) -> None:
        # gemma는 미리 올리지 않는다: 클라우드를 쓰는 동안 메모리 7.7GB를 비워 두려고. 클라우드가 실패하면 그때 올린다
        # (처음 한 번은 5초쯤 더 걸린다)
        return None

    async def aclose(self) -> None:
        await self.local.aclose()
        close = getattr(self.client, "close", None) or getattr(self.client, "aclose", None)
        if close:
            await close()


def _fatal(e: Exception) -> bool:
    """다시 해도 안 될 오류 (키 없음·틀림·권한·모델 이름): 이번 녹음은 클라우드를 그만 쓴다"""
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    return status in (400, 401, 403, 404)


class ClaudeBackend(CloudBackend):
    name = "claude"
    key_env = "ANTHROPIC_API_KEY"

    def __init__(self, worker_url: str, client=None):
        super().__init__(worker_url, client)
        self.model = CLAUDE_MODEL
        if self.client is None:
            from anthropic import AsyncAnthropic
            # 재시도는 하지 않는다: 늦으면 gemma로 넘어가는 게 낫다
            self.client = AsyncAnthropic(api_key=os.environ[self.key_env], max_retries=0, timeout=CLOUD_TOTAL_SEC)

    async def _stream(self, system: str, msgs: list[dict]):
        # 한 문장 번역이라 생각 없이 바로 쓰게 한다: 생각하는 동안은 화면에 아무것도 안 나와 첫 글자가 늦다.
        # Haiku 5.5는 effort low에서 생각을 끌 수 있다 (Opus 5.5 등은 끌 수 없어 effort low로만)
        extra = {"thinking": {"type": "disabled"}} if "haiku" in self.model else {}
        async with self.client.messages.stream(model=self.model, max_tokens=1024, system=system, messages=msgs,
                                               output_config={"effort": "low"}, **extra) as stream:
            async for text in stream.text_stream:
                if text:
                    yield text


class OpenAIBackend(CloudBackend):
    name = "openai"
    key_env = "OPENAI_API_KEY"

    def __init__(self, worker_url: str, client=None):
        super().__init__(worker_url, client)
        self.model = OPENAI_MODEL
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=httpx.Timeout(CLOUD_TOTAL_SEC, connect=3),
                                            headers={"Authorization": f"Bearer {os.environ[self.key_env]}"})

    async def _stream(self, system: str, msgs: list[dict]):
        body = {"model": self.model, "stream": True, "messages": [{"role": "system", "content": system}, *msgs]}
        async with self.client.stream("POST", OPENAI_URL, json=body) as r:
            if r.status_code != 200:
                await r.aread()
                raise httpx.HTTPStatusError(r.text[:120], request=r.request, response=r)
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    text = (json.loads(data).get("choices") or [{}])[0].get("delta", {}).get("content")
                except (ValueError, AttributeError, IndexError):
                    continue
                if text:
                    yield text


BACKENDS = {"ollama": OllamaBackend, "claude": ClaudeBackend, "openai": OpenAIBackend}


def make_backend(worker_url: str):
    """설정된 번역 백엔드. off이거나 모르는 이름이면 None (번역 없이 원문만 보여 준다).
    claude / openai인데 키가 없으면 이 Mac의 gemma로 (녹음 글이 밖으로 나가지 않는다)"""
    cls = BACKENDS.get(BACKEND)
    if cls is not None and issubclass(cls, CloudBackend) and not os.environ.get(cls.key_env):
        print(f"[voice-notes] TRANSLATE_BACKEND={BACKEND}인데 {cls.key_env}가 없어 이 Mac의 gemma로 번역합니다")
        cls = OllamaBackend
    return cls(worker_url) if cls else None


def other_lang(lang: str, pair: list[str]) -> str:
    """번역할 언어. 쌍이면 반대쪽, 셋 이상(예: 한·일+영어 ["ko", "ja", "en"])이면 첫째 언어는 둘째로, 나머지는 모두 첫째로
    (사용자 화면은 언제나 한국어로 보이고, 한국어 말은 상대 언어인 일본어로)"""
    return pair[1] if lang == pair[0] else pair[0]
