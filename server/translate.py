"""실시간 번역. 확정된 발화를 직전 몇 문장·용어집과 함께 보내 반대 언어로 옮긴다.

TRANSLATE_BACKEND: ollama(기본, 이 Mac의 gemma4) | off
- 백엔드는 translate(text, src, dst, context, terms) 하나만 맞추면 되게 해 두었다. Claude·OpenAI는 같은 모양으로
  클래스를 하나 더 만들고 BACKENDS에 넣으면 된다 (외부로 녹음 글이 나가므로 지금은 만들지 않는다).
- ollama는 워커 /llm을 거친다 (GPU_QUEUE면 워커 GPU 큐에서 실시간 받아쓰기 다음 차례로).
"""
import json
import os
import time

import httpx

from server import fix_guard

BACKEND = os.environ.get("TRANSLATE_BACKEND", "ollama").lower()
OLLAMA_MODEL = os.environ.get("TRANSLATE_OLLAMA_MODEL", os.environ.get("OLLAMA_MODEL", "gemma4:12b"))
# 번역 녹음 중에는 모델을 내리지 않게 넉넉히. 녹음이 끝나면 이만큼 뒤에 메모리(약 8GB)를 비운다
OLLAMA_KEEP_ALIVE = os.environ.get("TRANSLATE_KEEP_ALIVE", "5m")
# 워커 GPU 큐를 거칠지. 거치면 번역 하나(2~3초)가 도는 동안 실시간 받아쓰기가 기다려야 해서(큐는 돌고 있는 작업을 끊지
# 못한다) 3분 시험에서 틱이 76번 → 28~36번으로 줄고 확정도 늦었다. 0이면 Whisper와 GPU를 동시에 나눠 쓴다
GPU_QUEUE = os.environ.get("TRANSLATE_GPU_QUEUE", "0") != "0"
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
        self.model = OLLAMA_MODEL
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
                        fix: bool = False) -> tuple[str, dict]:
        """fix: 받아쓰기 보정도 같이 (짧은 조각이면 번역만). info에 fixed(받아들인 원문)·fix([[원래, 고친 것]])가 붙는다"""
        fix = fix and len(fix_guard.letters(text)) >= fix_guard.MIN_CHARS
        msgs = self._fix_messages(text, src, dst, context, terms) if fix else self._messages(text, src, dst, context, terms)
        payload = {"model": self.model, "messages": msgs, "think": False,
                   "keep_alive": OLLAMA_KEEP_ALIVE, "options": {"temperature": 0.2, "num_predict": 384 if fix else 256}}
        if fix:
            payload["format"] = "json"
        t0 = time.perf_counter()
        try:
            r = await self.http.post(f"{self.worker_url}/llm", json={"payload": payload, "priority": "batch", "queue": GPU_QUEUE})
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
        try:
            await self.http.post(f"{self.worker_url}/llm", json={"payload": {
                "model": self.model, "messages": [{"role": "user", "content": "hi"}], "think": False,
                "keep_alive": OLLAMA_KEEP_ALIVE, "options": {"num_predict": 1}}, "priority": "batch", "queue": GPU_QUEUE})
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        await self.http.aclose()


BACKENDS = {"ollama": OllamaBackend}


def make_backend(worker_url: str):
    """설정된 번역 백엔드. off이거나 모르는 이름이면 None (번역 없이 원문만 보여 준다)"""
    cls = BACKENDS.get(BACKEND)
    return cls(worker_url) if cls else None


def other_lang(lang: str, pair: list[str]) -> str:
    """번역할 언어. 쌍이면 반대쪽, 셋 이상(예: 한·일+영어 ["ko", "ja", "en"])이면 첫째 언어는 둘째로, 나머지는 모두 첫째로
    (사용자 화면은 언제나 한국어로 보이고, 한국어 말은 상대 언어인 일본어로)"""
    return pair[1] if lang == pair[0] else pair[0]
