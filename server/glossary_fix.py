"""정밀 처리 결과에서 한글로 적힌 영어 용어를 용어집 표기로 고친다 (GLOSSARY_FIX=1일 때만).

Whisper도 용어집 힌트를 줘도 "틸트", "볼트", "네이버 리스트"처럼 영어 용어를 한글로 적는 경우가 있다.
용어마다 한글 발음 후보를 만들고(약어는 알파벳 이름을 이어 붙이고, 흔한 단어는 아래 표의 표기,
용어집의 misheard_as), 줄마다 띄어쓰기를 무시한 음절열에서 자모 편집 거리가 가까운 구간을 용어로 바꾼다.
바꾼 기록은 원래 표기와 함께 결과 json의 glossary_fix에 남기고, 바뀐 줄의 원래 글은 line_original에 둔다
(화면에서 바뀐 용어를 누르면 되돌리고, 그 표기는 용어집 keep_forms에 "바꾸지 않음"으로 기억한다).
흔한 한국어 단어와 같은 표기(COMMON_KO: "볼트" 등)는 바꾸지 않고 제안(suggest)만 남긴다.
시험: bench/scripts/glossary_fix.py (LTE 대화에서 영어 용어 적중률 51% → 69%)
"""
import re

LETTER = dict(A="에이", B="비", C="씨", D="디", E="이", F="에프", G="지", H="에이치", I="아이", J="제이",
              K="케이", L="엘", M="엠", N="엔", O="오", P="피", Q="큐", R="알", S="에스", T="티", U="유",
              V="브이", W="더블유", X="엑스", Y="와이", Z="지")
DIGIT = {"1": ["원", "일"], "2": ["투", "이"], "5": ["파이브", "오"]}
# 약어가 아닌 단어의 흔한 한글 표기. 용어집에 있는 용어만 쓰인다.
WORDS = {
    "paging": ["페이징"], "bearer": ["베어러"], "VoLTE": ["볼테", "볼티", "볼트", "보르테"],
    "call drop": ["콜드롭", "콜드랍"], "handover": ["핸드오버", "핸도버", "핸드오바"],
    "neighbor list": ["네이버리스트"], "MIMO": ["마이모", "미모"],
    "throughput": ["쓰루풋", "스루풋"], "downlink": ["다운링크"], "uplink": ["업링크"],
    "carrier aggregation": ["캐리어어그리게이션"], "coverage": ["커버리지"],
    "interference": ["인터피어런스", "인터퍼런스"], "overshooting": ["오버슈팅"], "tilt": ["틸트"],
    "drive test": ["드라이브테스트"], "scheduler": ["스케줄러", "스케쥴러"],
    "parameter": ["파라미터", "파라메터"], "threshold": ["쓰레숄드", "스레숄드", "쓰레쉬홀드"],
    "rollback": ["롤백"], "dBm": ["디비엠"], "GHz": ["기가헤르츠", "기가헤르쯔"], "5G NR": ["파이브지엔알"],
}

# 용어의 한글 발음이면서 평소 한국어로도 다른 뜻으로 쓰는 말. 이 표기는 자동으로 바꾸지 않고 제안만 한다.
# 12/9 실제 사무실 녹음(통신 업무 대화)에서 "볼트 패스하고 볼트"가 "VoLTE 패스하고 VoLTE"로 잘못 바뀌었다.
# 주변 문맥(앞뒤 줄의 영어 약어)으로 가리려 해도 그 줄은 통신 용어가 가득한 대화 한가운데라 가릴 수 없었다
# → 문맥 대신 목록으로 정한다. 용어의 뜻 그대로 쓰는 외래어(스케줄러, 커버리지, 페이징 등)는 넣지 않는다
COMMON_KO = {
    "볼트", "미모", "패스", "포트", "노트", "코어", "프로", "에이스", "오케이", "티비", "모드", "파일", "사이트", "시트",
    "스케일", "레이스", "베이스", "케이스", "에스", "엑스", "피스", "메일", "셀프", "마스터", "에어", "아이", "오디",
}

CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
HANGUL = re.compile("[가-힣]")


def jamo(s: str) -> str:
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [CHO[c // 588], JUNG[c % 588 // 28], JONG[c % 28].strip()]
        else:
            out.append(ch)
    return "".join(out)


def _edit(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def _spell(term: str) -> list[str]:
    """약어(영문·숫자 5자 이하)는 알파벳 이름을 이어 붙인다. eNB처럼 소문자가 섞여도 한 글자씩 읽는다."""
    if term in WORDS:
        return WORDS[term]
    t = term.replace(" ", "")
    if not re.fullmatch(r"[A-Za-z0-9]+", t) or len(t) > 5:
        return []
    outs = [""]
    for ch in t:
        outs = [o + p for o in outs for p in DIGIT.get(ch, [LETTER.get(ch.upper(), "")])]
    return outs


def auto_forms(term: str) -> list[str]:
    """용어집에 적힌 것과 별개로 자동으로 만드는 한글 발음 후보 (알파벳 이름, WORDS 표). 화면 표시용"""
    return _spell(term)


def candidates(terms: list[dict]) -> list[tuple[str, str, str, int, bool]]:
    """(용어, 한글 후보, 후보 자모, 허용 편집 거리, 제안만 하나). 3음절 이하 후보는 정확히 같을 때만 바꾼다.
    자모 1개 차이를 허용했더니 "많이 모(여)", "마이미"를 MIMO(마이모)로 바꿨다.
    사용자가 되돌린 표기(keep_forms)는 빼고, 흔한 한국어 단어(COMMON_KO)는 제안만 한다"""
    out = set()
    for t in terms:
        keep = {k.replace(" ", "") for k in t.get("keep_forms") or []}
        for c in _spell(t["term"]) + [m for m in t.get("misheard_as") or [] if HANGUL.search(m)]:
            c = c.replace(" ", "")
            if len(c) >= 2 and c not in keep:
                j = jamo(c)
                out.add((t["term"], c, j, 0 if len(c) <= 3 else int(0.2 * len(j)), c in COMMON_KO))
    return sorted(out, key=lambda x: -len(x[1]))


def fix(text: str, cands) -> tuple[str, list[dict]]:
    syl = [(i, ch) for i, ch in enumerate(text) if not ch.isspace()]  # 띄어쓰기를 뺀 음절과 원래 위치
    s = "".join(ch for _, ch in syl)
    sj = [jamo(ch) for ch in s]
    hits, pos = [], 0
    while pos < len(s):
        best = None
        for term, c, cj, lim, sug in cands:
            for L in (len(c) - 1, len(c)):  # 한 음절 긴 창은 앞 글자(지난"주"케이피아이)까지 먹어서 뺐다
                if L < 2 or pos + L > len(s) or not HANGUL.fullmatch(s[pos]) or not all(
                        HANGUL.fullmatch(ch) for ch in s[pos:pos + L]):
                    continue
                w = "".join(sj[pos:pos + L])
                if abs(len(w) - len(cj)) > lim:
                    continue
                d = _edit(w, cj)
                if d <= lim and (best is None or (d / len(cj), -L) < (best[0], -best[2])):
                    best = (d / len(cj), term, L, sug)
        if best:
            hits.append({"pos": pos, "len": best[2], "from": s[pos:pos + best[2]], "to": best[1],
                         **({"suggest": True} if best[3] else {})})
            pos += best[2]
        else:
            pos += 1
    out = text
    for h in reversed([h for h in hits if not h.get("suggest")]):
        a, b = syl[h["pos"]][0], syl[h["pos"] + h["len"] - 1][0] + 1
        out = out[:a] + f" {h['to']} " + out[b:]
    return re.sub(r" +", " ", out).strip(), hits


def _entry(line, h: dict) -> dict:
    return {"line": line, "from": h["from"], "to": h["to"], **({"suggest": True} if h.get("suggest") else {})}


def apply(result: dict, terms: list[dict]) -> dict:
    """결과의 lines와 text를 고치고, 바꾼 기록(줄 번호, 원래 표기, 바꾼 용어, 제안만 했으면 suggest)을
    result["glossary_fix"]에, 바뀌거나 제안이 붙은 줄의 원래 글을 result["line_original"]에 남긴다."""
    cands = candidates(terms)
    result.setdefault("text_original", result.get("text", ""))  # 되돌릴 때 쓴다 (lines는 words로 다시 만들 수 있다)
    log, orig = [], {}
    for i, ln in enumerate(result.get("lines") or []):
        before = ln["text"]
        ln["text"], hits = fix(before, cands)
        if hits:
            orig[str(i)] = before
        log += [_entry(i, h) for h in hits]
    if result.get("lines"):
        result["text"] = " ".join(ln["text"] for ln in result["lines"])
    else:
        result["text"], hits = fix(result.get("text", ""), cands)
        log += [_entry(None, h) for h in hits]
    result["glossary_fix"] = log
    result["line_original"] = orig
    return result


def relabel(result: dict, line: int, src: str, dst: str, action: str) -> int:
    """화면에서 줄 하나의 용어 바꾸기를 고친다. action: revert(바꾼 것을 원래 표기로) | apply(제안대로 바꾸기)
    | ignore(제안 지우기). 줄 글을 원래 글(line_original)에서 남은 바꾸기만으로 다시 만든다. 바뀐 기록 수를 돌려준다.
    원래 글이 없는 예전 결과는 지금 글에서 용어를 원래 표기로 그대로 바꾼다"""
    log = result.get("glossary_fix") or []
    mine = [f for f in log if f.get("line") == line and f["from"] == src and f["to"] == dst]
    if action == "revert":
        mine = [f for f in mine if not f.get("suggest")]
        keep = [f for f in log if f not in mine]
    elif action == "apply":
        mine = [f for f in mine if f.get("suggest")]
        for f in mine:
            f.pop("suggest")
        keep = log
    else:
        mine = [f for f in mine if f.get("suggest")]
        keep = [f for f in log if f not in mine]
    if not mine:
        return 0
    ln = result["lines"][line]
    base = (result.get("line_original") or {}).get(str(line))
    if base is not None:
        # 원래 글에 이 줄에서 남은(제안이 아닌) 바꾸기만 정확히 다시 한다
        pairs = {(f["to"], f["from"]) for f in keep if f.get("line") == line and not f.get("suggest")}
        ln["text"], _ = fix(base, [(to, fr, jamo(fr), 0, False) for to, fr in sorted(pairs, key=lambda x: -len(x[1]))])
    elif action == "revert":
        # 원래 글이 있을 때처럼 이 줄의 같은 표기는 모두 함께 바꾼다 (한 곳을 눌러도 줄 전체)
        ln["text"] = re.sub(rf"(?<!\S){re.escape(dst)}(?!\S)", src, ln["text"])
    elif action == "apply":
        ln["text"] = re.sub(r"\s*".join(map(re.escape, src)), f" {dst} ", ln["text"])
        ln["text"] = re.sub(r" +", " ", ln["text"]).strip()
    result["glossary_fix"] = keep
    result["text"] = " ".join(x["text"] for x in result["lines"])
    return len(mine)
