"""녹음 요약. 기본은 이 Mac의 Ollama(gemma4:12b)로 하고, ANTHROPIC_API_KEY가 있을 때만 Claude를 쓴다.

SUMMARY_BACKEND: auto(키가 있으면 anthropic, 없으면 ollama) | ollama | anthropic | off
Ollama는 Whisper와 같은 GPU를 쓰므로, 부르는 쪽(server/app.py)이 실시간 녹음이 끝날 때까지 미룬다.
시험: bench/scripts/summary_check.py
"""
import os
import time

import requests

BACKEND = os.environ.get("SUMMARY_BACKEND", "auto").lower()
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
# 다 쓰면 잠시 뒤 메모리(약 8GB)를 비운다
OLLAMA_KEEP_ALIVE = os.environ.get("OLLAMA_KEEP_ALIVE", "2m")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
NUM_CTX_MAX = 32768
# 이보다 긴 전사는 조각별로 요약한 뒤 합친다. Ollama의 mlx 실행기는 num_ctx를 무시하고 문맥이 16,384토큰으로 고정이라
# (넘치면 앞부분이 말없이 잘린다) 출력 몫을 빼고 약 24,000자(한국어 전사 1.7자/토큰)까지만 한 번에 넣는다.
# 48분 대담(22,185자 = 12,588토큰)은 한 번에 68초로 충분히 좋았다
CHUNK_CHARS = int(os.environ.get("SUMMARY_CHUNK_CHARS", "24000"))

PART_PROMPT = """다음은 긴 녹음을 받아쓴 내용 중 {i}/{n}번째 부분이야. 이 부분에서 나온 내용을 한국어 불릿으로 빠짐없이 정리해줘.
결정된 것, 할 일(담당자/기한), 숫자와 고유명사는 꼭 남겨. 받아쓰기 오타는 문맥에 맞게 읽고, 없는 내용은 지어내지 마.

전사 내용:
{transcript}
"""

PROMPT = """다음은 회의/대화를 녹음해서 텍스트로 변환한 내용이야. 아래 형식으로 한국어로 정리해줘.
받아쓰기라 틀린 글자가 있을 수 있으니 문맥에 맞게 읽되, 전사에 없는 내용은 지어내지 마.
의미 있는 대화가 거의 없으면(잡음, 짧은 감탄사, 몇 마디뿐) 각 항목에 "내용이 거의 없음"이라고만 써.
줄 앞의 [ ] 안은 말한 사람이야. [화자 N]이 아니라 이름이 적혀 있으면 요약에서도 그 이름으로 써.

## 핵심 요약
(2~3문장)

## 주요 논의 내용
- (불릿으로 정리)

## 결정 사항
- (있으면 불릿, 없으면 "없음")

## 액션 아이템
- (담당자/기한이 언급됐으면 포함, 없으면 "없음")

---
전사 내용:
{transcript}
"""


class SummaryError(RuntimeError):
    pass


def backend() -> str | None:
    """실제로 쓸 요약 방식. None이면 요약하지 않는다"""
    if BACKEND == "off":
        return None
    if BACKEND == "anthropic":
        return "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else None
    if BACKEND == "ollama":
        return "ollama"
    return "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "ollama"


def label(info: dict) -> str:
    return f"로컬 요약 ({info['model']})" if info.get("backend") == "ollama" else f"Claude 요약 ({info.get('model')})"


def clean(text: str) -> str:
    """첫 "## " 앞의 군더더기("요청하신 형식에 맞춰…")를 자른다"""
    text = text.strip()
    i = text.find("## ")
    return text[i:].strip() if i > 0 else text


def num_ctx(prompt: str, out_tokens: int = 2048) -> int:
    # 한국어 전사는 gemma 토큰 1개가 대략 1.7자(22,185자 = 12,588토큰). 넉넉히 0.75토큰/자로 잡고 4096 단위로 올린다
    need = int(len(prompt) * 0.75) + out_tokens
    return min(NUM_CTX_MAX, max(4096, -(-need // 4096) * 4096))


def _ollama(prompt: str) -> tuple[str, dict]:
    try:
        r = requests.post(f"{OLLAMA_URL}/api/generate", json={
            "model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "think": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": {"temperature": 0.2, "num_ctx": num_ctx(prompt)},
        }, timeout=(5, 900))
    except requests.ConnectionError as e:
        raise SummaryError(f"Ollama({OLLAMA_URL})에 연결할 수 없어요. Ollama가 켜져 있는지 확인해 주세요.") from e
    except requests.Timeout as e:
        raise SummaryError("Ollama 요약이 15분 안에 끝나지 않았어요.") from e
    if not r.ok:
        raise SummaryError(f"Ollama 오류 {r.status_code}: {r.text[:200]}")
    d = r.json()
    return d.get("response", ""), {"prompt_tokens": d.get("prompt_eval_count"), "out_tokens": d.get("eval_count")}


def _anthropic(prompt: str) -> str:
    from anthropic import Anthropic

    message = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"]).messages.create(
        model=ANTHROPIC_MODEL, max_tokens=1500, messages=[{"role": "user", "content": prompt}])
    return "".join(block.text for block in message.content if block.type == "text")


def summarize(transcript: str) -> tuple[str, dict] | None:
    """(요약, 정보{backend, model, sec, ...}). 요약하지 않는 설정이면 None, 실패하면 SummaryError"""
    which = backend()
    if which is None or not transcript.strip():
        return None
    started = time.perf_counter()
    prompt = PROMPT.format(transcript=transcript.strip())
    if which == "anthropic":
        text, info = _anthropic(prompt), {"model": ANTHROPIC_MODEL}
    elif len(transcript) <= CHUNK_CHARS:
        text, info = _ollama(prompt)
        info["model"] = OLLAMA_MODEL
    else:
        # 긴 녹음: 줄 단위로 조각을 나눠 부분 정리를 만든 뒤, 부분 정리들을 원래 형식으로 요약한다
        parts, cur = [], ""
        for line in transcript.strip().splitlines(keepends=True):
            if cur and len(cur) + len(line) > CHUNK_CHARS:
                parts.append(cur)
                cur = ""
            cur += line
        parts.append(cur)
        notes = [_ollama(PART_PROMPT.format(i=i + 1, n=len(parts), transcript=t))[0].strip() for i, t in enumerate(parts)]
        merged = "\n\n".join(f"[{i + 1}/{len(parts)}부분 정리]\n{n}" for i, n in enumerate(notes))
        text, info = _ollama(PROMPT.replace("텍스트로 변환한 내용이야", "텍스트로 변환한 뒤 부분별로 정리한 내용이야")
                             .format(transcript=merged))
        info.update(model=OLLAMA_MODEL, chunks=len(parts))
    text = clean(text)
    if not text:
        raise SummaryError("요약 결과가 비어 있어요.")
    return text, {"backend": which, **info, "sec": round(time.perf_counter() - started, 1), "chars": len(transcript)}
