"""Zipformer처럼 영어 용어를 한글로 적는 받아쓰기 결과를 용어집으로 고친다 (시험용).

용어마다 한글 발음 후보를 만들고(약어는 알파벳 이름을 이어 붙이고, 단어는 손으로 적은 표기,
용어집의 misheard_as), 받아쓴 글을 띄어쓰기를 무시한 음절열로 보고 자모 단위 편집 거리가
가까운 구간을 영어 용어로 바꾼다.

사용법: python glossary_fix.py <받아쓰기 json> <용어집 json> <결과 json> [정답 json]
정답을 주면 바꾼 것마다 정답에 그 용어가 있었는지 세어 엉뚱하게 바꾼 수를 추정한다.
"""
import collections
import json
import re
import sys
from pathlib import Path

LETTER = dict(A="에이", B="비", C="씨", D="디", E="이", F="에프", G="지", H="에이치", I="아이", J="제이",
              K="케이", L="엘", M="엠", N="엔", O="오", P="피", Q="큐", R="알", S="에스", T="티", U="유",
              V="브이", W="더블유", X="엑스", Y="와이", Z="지")
DIGIT = {"1": ["원", "일"], "2": ["투", "이"], "5": ["파이브", "오"]}
# 약어가 아닌 단어의 흔한 한글 표기
WORDS = {
    "paging": ["페이징"], "bearer": ["베어러", "베어러"], "VoLTE": ["볼테", "볼티", "볼트", "보르테"],
    "call drop": ["콜드롭", "콜드랍"], "handover": ["핸드오버", "핸도버", "핸드오바"],
    "neighbor list": ["네이버리스트", "네이버리스트"], "MIMO": ["마이모", "미모"],
    "throughput": ["쓰루풋", "스루풋", "쓰루풋"], "downlink": ["다운링크"], "uplink": ["업링크"],
    "carrier aggregation": ["캐리어어그리게이션"], "coverage": ["커버리지"],
    "interference": ["인터피어런스", "인터퍼런스"], "overshooting": ["오버슈팅"], "tilt": ["틸트"],
    "drive test": ["드라이브테스트"], "scheduler": ["스케줄러", "스케쥴러"],
    "parameter": ["파라미터", "파라메터"], "threshold": ["쓰레숄드", "스레숄드", "쓰레쉬홀드"],
    "rollback": ["롤백"], "dBm": ["디비엠"], "GHz": ["기가헤르츠", "기가헤르쯔"], "5G NR": ["파이브지엔알"],
}

CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"


def jamo(s: str) -> str:
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [CHO[c // 588], JUNG[c % 588 // 28], JONG[c % 28].strip()]
        else:
            out.append(ch)
    return "".join(out)


def edit(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def spell(term: str) -> list[str]:
    """약어(대문자·숫자 위주)는 알파벳 이름을 이어 붙인다. eNB, gNB처럼 소문자가 섞여도 한 글자씩 읽는다."""
    if term in WORDS:
        return WORDS[term]
    t = term.replace(" ", "")
    if not re.fullmatch(r"[A-Za-z0-9]+", t) or len(t) > 5:
        return []
    outs = [""]
    for ch in t:
        opts = DIGIT.get(ch, [LETTER.get(ch.upper(), "")])
        outs = [o + p for o in outs for p in opts]
    return outs


def candidates(glossary: dict) -> list[tuple[str, str]]:
    cands = []
    for t in glossary["terms"]:
        for c in spell(t["term"]) + [m for m in t.get("misheard_as") or [] if re.search("[가-힣]", m)]:
            c = c.replace(" ", "")
            if len(c) >= 2:
                cands.append((t["term"], c))
    return sorted(set(cands), key=lambda x: -len(x[1]))


def allowed(n_syl: int) -> float:
    # 짧은 후보는 일반 단어와 겹치기 쉬워서 정확히 같아야 바꾼다
    return 0 if n_syl <= 2 else 1 if n_syl == 3 else 0.2


def fix(text: str, cands) -> tuple[str, list[dict]]:
    syl = [(i, ch) for i, ch in enumerate(text) if not ch.isspace()]  # 띄어쓰기를 뺀 음절과 원래 위치
    s = "".join(ch for _, ch in syl)
    cj = [(term, c, jamo(c)) for term, c in cands]
    hits, pos = [], 0
    while pos < len(s):
        best = None
        for term, c, cjam in cj:
            n = len(c)
            for L in {n - 1, n}:  # 한 음절 긴 창은 앞 글자(지난"주"케이피아이)까지 먹어서 뺐다
                if L < 2 or pos + L > len(s) or not re.fullmatch("[가-힣]+", s[pos:pos + L]):
                    continue
                d = edit(jamo(s[pos:pos + L]), cjam)
                lim = allowed(n)
                ok = d <= (lim * len(cjam) if lim < 1 else lim)
                if ok and (best is None or (d / len(cjam), -L) < (best[0], -best[2])):
                    best = (d / len(cjam), term, L, c)
        if best:
            hits.append({"pos": pos, "len": best[2], "from": s[pos:pos + best[2]], "to": best[1], "cand": best[3]})
            pos += best[2]
        else:
            pos += 1
    # 원래 글에서 바꾼 구간을 용어로 갈아 끼운다 (뒤에서부터)
    out = text
    for h in reversed(hits):
        a, b = syl[h["pos"]][0], syl[h["pos"] + h["len"] - 1][0] + 1
        out = out[:a] + f" {h['to']} " + out[b:]
    return re.sub(r" +", " ", out).strip(), hits


if __name__ == "__main__":
    src, gl, dst = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    res = json.loads(src.read_text(encoding="utf-8"))
    text, hits = fix(res["text"], candidates(json.loads(gl.read_text(encoding="utf-8"))))
    dst.write_text(json.dumps({"text": text, "replacements": hits}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"바꾼 곳 {len(hits)}개")
    if len(sys.argv) > 4:
        ref = " ".join(t["text"] for t in json.loads(Path(sys.argv[4]).read_text(encoding="utf-8"))).lower()
        made = collections.Counter(h["to"] for h in hits)
        wrong = {t: n - min(n, ref.count(t.lower())) for t, n in made.items() if n > ref.count(t.lower())}
        print(f"정답보다 많이 바꾼 용어(엉뚱한 바꿈 추정): {sum(wrong.values())}개 {wrong}")
    for h in hits:
        print(f"  {h['from']} → {h['to']}  (후보 {h['cand']})")
