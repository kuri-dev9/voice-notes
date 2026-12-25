"""실시간으로 받아쓴 글이 요약해도 될 만한지 가볍게 본다 (모델을 돌리지 않는다. 말소리 구간은 워커의 작은 VAD, CPU).

기준은 저장된 녹음의 숫자만 읽어서 정했다. 말소리 1초당 글자 수: 멀쩡한 회의 셋 4.3~5.0, 짧은 통화 3.2, 거의 못 알아들은 녹음 1.7.
멀쩡한 글이 걸리는 것보다 나쁜 글을 놓치는 쪽을 택했다: 하나로 판단할 때는 아주 적을 때만, 그보다 나으면 다른 두 신호도 함께 나빠야 한다.
"""
import re

MIN_TALK = 20.0            # 말소리(초)가 이보다 짧으면 판단하지 않는다
RATE_BAD = 2.2             # 말소리 1초당 글자 수가 이보다 적으면 그것만으로
RATE_LOW = 3.2             # 이보다 적으면서 아래 둘도 넘으면
RUN_RATE_LOW = 3.5         # 말소리 구간을 모를 때: 낱말이 이어진 시간 1초당 글자 수 (쉼을 빼서 조금 크게 나온다)
ONE_MANY = 0.25            # 한 글자 낱말의 비율 (멀쩡한 글 0.13~0.20)
FRAG_MANY = 0.18           # 앞뒤가 0.7초 넘게 빈 세 글자 이하 조각의 비율 (멀쩡한 글 0.03~0.07)
PAUSE = 0.7


def _n(s: str) -> int:
    return len(re.sub(r"[\W_]", "", s))


def measure(result: dict, speech: list | None) -> dict:
    lines, words = result.get("lines") or [], result.get("words") or []
    chars = sum(_n(ln["text"]) for ln in lines)
    toks = [t for ln in lines if ln.get("lang", "ko") == "ko" for t in ln["text"].split()]
    runs: list[list] = []
    for w in words:
        if runs and w["start"] - runs[-1][1] <= PAUSE:
            runs[-1][1] = w["end"]
            runs[-1][2] += _n(w["word"])
        else:
            runs.append([w["start"], w["end"], _n(w["word"])])
    talk = sum(b - a for a, b in speech) if speech else sum(b - a for a, b, _ in runs)
    return {"by": "speech" if speech else "words", "talk": round(talk, 1), "rate": round(chars / max(talk, 0.1), 2),
            "one": round(sum(_n(t) <= 1 for t in toks) / max(1, len(toks)), 2),
            "frag": round(sum(n <= 3 for _, _, n in runs) / max(1, len(runs)), 2)}


def poor(m: dict) -> bool:
    if m["talk"] < MIN_TALK:
        return False
    if m["by"] == "speech" and m["rate"] < RATE_BAD:
        return True
    return m["rate"] < (RATE_LOW if m["by"] == "speech" else RUN_RATE_LOW) and m["one"] >= ONE_MANY and m["frag"] >= FRAG_MANY
