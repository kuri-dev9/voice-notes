"""실시간 번역 (TongHae 방식). 확정된 발화를 한 줄씩 차례로 한국어로 옮긴다.

- 출력은 한국어만: 일본어·영어 발화는 번역하고, 한국어 발화는 받아쓰기만 한다 (번역 모델을 부르지 않는다).
- 시스템 프롬프트는 녹음 내내 똑같다 (Ollama가 앞부분 계산을 다시 쓴다). 이번 문장에서 걸린 용어 0~5개, 금액, 숨은 뜻 노트만
  사용자 글에 넣는다. 문맥은 직전 2턴(원문 => 번역).
- think 끔, temperature 0, 출력 길이는 입력 글자 × 1.5 (200~1024 토큰). 흘려 받는 대로 on_text로 넘긴다.
- 모델은 설정의 번역 모델 하나(기본 gemma4:12b)이고 이 맥의 Ollama만 쓴다. 클라우드로는 보내지 않는다.
"""
import json
import os
import time

import httpx

from server import amounts, power, settings

KEEP_ALIVE = os.environ.get("TRANSLATE_KEEP_ALIVE", "5m")  # 녹음이 끝나면 power.ollama_end()가 바로 내린다
CONTEXT_TURNS = 2
TIMEOUT = httpx.Timeout(60, connect=5)
SYSTEM = ("당신은 회의의 실시간 통역사입니다. 사용자가 준 발화(Utterance)를 한국어로만 번역하세요. "
          "번역문만 출력하고 설명·따옴표·원문은 붙이지 마세요. 발화는 음성 인식 결과라 작은 오류가 있거나 끊겼을 수 있으니 "
          "뜻을 살려 자연스럽게 옮기고, 말하지 않은 것은 더하지 마세요. 용어는 주어진 대로(용어: 줄의 표기) 쓰고, "
          "노트에 적힌 뉘앙스(완곡한 거절 등)를 살리고, 금액은 금액: 줄의 한국어 표기대로 옮기세요. "
          "참고 정보와 노트는 뉘앙스 판단에만 쓰고 번역문에 옮기지 마세요. 괄호 풀이를 덧붙이지 마세요. "
          "이름·숫자·약어·제품 이름은 원문 표기를 유지하고, 정중한 존댓말(-요/-습니다)로 옮기세요.")
LANG_TAG = {"ja": "ja", "en": "en", "zh": "zh", "ko": "ko"}


def max_tokens(text: str) -> int:
    return max(200, min(1024, int(len(text) * 1.5)))


def build_messages(text: str, lang: str, found: dict, history: list[tuple[str, str]]) -> list[dict]:
    """found: term_match.Matcher.correct()의 결과 (없으면 빈 것)"""
    parts = []
    if history:
        parts.append("Previous utterances:\n" + "\n".join(f"- {s} => {k}" for s, k in history[-CONTEXT_TURNS:]))
    terms = found.get("terms") or []
    if terms:
        parts.append("\n".join(f"용어: {t['surface']} = {t['term']}" + (" (일 수 있음)" if t["kind"] == "sound" else "") for t in terms))
    notes = found.get("nuance") or []
    if notes:
        parts.append("\n".join(f"참고(번역문에 쓰지 말 것): {n['term']} — {n['note']}" for n in notes))
    if found.get("amounts"):
        parts.append("\n".join(f"금액: {a['text']} = {amounts.ko_label(a)}" for a in found["amounts"]))
    parts.append(f"Utterance ({LANG_TAG.get(lang, lang)}): {text}")
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n\n".join(parts)}]


class TranslateError(RuntimeError):
    pass


class LiveTranslator:
    """한 녹음에 하나. 번역은 부르는 쪽(StreamSession._translate_loop)이 한 번에 하나씩 차례로 부른다"""
    name = "ollama"

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.model, self.url = settings.translate_model(), settings.ollama_url()  # 이 녹음이 끝날 때까지 이 값으로
        self.http = client or httpx.AsyncClient(timeout=TIMEOUT)
        self.history: list[tuple[str, str]] = []  # (원문, 번역). 한국어 발화는 (원문, 원문)
        self.last_done: dict = {}  # 마지막 번역의 Ollama 끝 응답 (eval_count 등, 기록용)

    def remember(self, src: str, ko: str) -> None:
        self.history = (self.history + [(src, ko)])[-CONTEXT_TURNS:]

    async def _stream(self, msgs: list[dict], limit: int):
        body = {"model": self.model, "messages": msgs, "stream": True, "think": False, "keep_alive": KEEP_ALIVE,
                "options": {"temperature": 0, "num_predict": limit}}
        async with self.http.stream("POST", f"{self.url}/api/chat", json=body) as r:
            if r.status_code != 200:
                await r.aread()
                raise TranslateError(f"Ollama {r.status_code}: {r.text[:160]}")
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                if obj.get("error"):
                    raise TranslateError(str(obj["error"])[:160])
                piece = (obj.get("message") or {}).get("content")
                if piece:
                    yield piece, False
                if obj.get("done"):
                    self.last_done = {k: obj.get(k) for k in ("eval_count", "eval_duration", "prompt_eval_count", "prompt_eval_duration", "load_duration", "total_duration")}
                    yield "", obj.get("done_reason") == "length"

    async def translate(self, text: str, lang: str, found: dict, on_text=None) -> tuple[str, dict]:
        msgs = build_messages(text, lang, found, self.history)
        limit = max_tokens(text)
        t0, first, out, cut = time.perf_counter(), None, "", False
        power.ollama_used(self.url, self.model)
        try:
            async for piece, length in self._stream(msgs, limit):
                cut = cut or length
                if piece:
                    first = first if first is not None else round(time.perf_counter() - t0, 3)
                    out += piece
                    if on_text:
                        on_text(out.strip())
        except httpx.HTTPError as e:
            raise TranslateError(f"Ollama에 연결할 수 없어요: {e}") from e
        out = out.strip().strip('"').strip()
        if not out:
            raise TranslateError("빈 번역")
        self.remember(text, out)
        return out, {"sec": round(time.perf_counter() - t0, 3), "first": first, "truncated": cut, "max_tokens": limit}

    async def warmup(self) -> None:
        """녹음을 시작할 때 모델을 미리 올린다 (번역과 같은 시스템 프롬프트로, 그 계산도 남게)"""
        power.ollama_used(self.url, self.model)
        try:
            async for _ in self._stream([{"role": "system", "content": SYSTEM}, {"role": "user", "content": "Utterance (en): Good morning."}], 8):
                pass
        except (httpx.HTTPError, TranslateError, ValueError):
            pass

    async def aclose(self) -> None:
        await self.http.aclose()
