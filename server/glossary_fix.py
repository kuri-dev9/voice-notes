"""정밀 처리 결과에서 한글로 적힌 영어 용어를 용어집 표기로 고친다 (GLOSSARY_FIX=1일 때만).

Whisper도 용어집 힌트를 줘도 "틸트", "볼트", "네이버 리스트"처럼 영어 용어를 한글로 적는 경우가 있다.
용어마다 한글 발음 후보를 만들고(약어는 알파벳 이름을 이어 붙이고, 흔한 단어는 아래 표의 표기,
용어집의 misheard_as), 줄마다 띄어쓰기를 무시한 음절열에서 자모 편집 거리가 가까운 구간을 용어로 바꾼다.
바꾼 기록은 원래 표기와 함께 결과 json의 glossary_fix에 남기고, 바뀐 줄의 원래 글은 line_original에 둔다
(화면에서 바뀐 용어를 누르면 되돌리고, 그 표기는 용어집 keep_forms에 "바꾸지 않음"으로 기억한다).
흔한 한국어 단어와 같은 표기(COMMON_KO: "볼트" 등)는 바꾸지 않고 제안(suggest)만 남긴다.
시험: bench/scripts/glossary_fix.py (LTE 대화에서 영어 용어 적중률 51% → 69%)

끝난 녹음은 다시 받아쓰지 않고 review로 바꿀 곳을 미리 보여 주고 apply_picks로 고른 것만 바꾼다. 줄 글을 직접 고치는 것은
edit_line·unedit_line. 사용자가 "앞으로도 이렇게 고치기"로 기억시킨 표기는 용어집 user_forms에 있고 낱말 단위로만 바꾼다.
"""
import difflib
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

# 우리말처럼 쓰는 외래어. 녹음에서 저절로 들어온 용어(source=ai)가 이 말을 영문으로 바꾸려 하면 제안만 한다
# (시험 녹음에서 gemma가 demo를 용어로 골라 "데모"가 모두 "demo"로 바뀌었다). 사용자가 직접 넣은 용어와 표기는 그대로 바꾼다
LOAN_KO = {
    "데모": "demo", "미팅": "meeting", "링크": "link", "팀": "team", "메뉴": "menu", "버튼": "button", "서버": "server",
    "시스템": "system", "데이터": "data", "리포트": "report", "프로젝트": "project", "테스트": "test", "샘플": "sample",
    "스케줄": "schedule", "플랜": "plan", "이슈": "issue", "피드백": "feedback", "아이디어": "idea", "컨셉": "concept",
    "서비스": "service", "솔루션": "solution", "플랫폼": "platform", "프로그램": "program", "소프트웨어": "software",
    "하드웨어": "hardware", "펌웨어": "firmware", "업데이트": "update", "버전": "version", "모델": "model", "디자인": "design",
    "화이트보드": "whiteboard", "컴퓨터": "computer", "노트북": "notebook", "인터넷": "internet", "네트워크": "network",
    "모바일": "mobile", "이메일": "email", "메시지": "message", "카메라": "camera", "배터리": "battery", "센서": "sensor",
    "비디오": "video", "오디오": "audio", "이벤트": "event", "시나리오": "scenario", "리스트": "list", "폴더": "folder",
    "클릭": "click", "로그인": "login", "계정": "account", "에이전시": "agency", "컨설팅": "consulting", "마케팅": "marketing",
    "고객": "customer", "프로세스": "process", "프로토타입": "prototype", "템플릿": "template", "대시보드": "dashboard",
    "모니터링": "monitoring", "인터페이스": "interface", "시뮬레이션": "simulation", "가이드": "guide", "카테고리": "category",
}
LOAN_EN = set(LOAN_KO.values())
PLAIN_WORD = re.compile(r"[A-Za-z][a-z]+(?: [a-z]+)*")  # 약어·제품명이 아닌 보통 영어 낱말 ("demo", "Link")

# 사용자가 기억시킨 표기는 낱말 단위로만 바꾼다: 낱말 첫머리에서 시작하고 뒤에는 조사만 올 수 있다
# ("프로그" → "프로브"가 "프로그램"을 건드리지 않게)
JOSA = re.compile("(?:(?:들|이|가|은|는|을|를|에|의|도|만|과|와|로|나|야|요|랑|께|든|란|라|고|인|인데|으로|에서|에게|한테|부터|까지|"
                  "처럼|보다|마다|조차|하고|이나|이랑|이란|이든|라는|이라는|라고|이라고|라서|이라서|이고|이며|라면|이라면|이요|예요|"
                  "이에요|입니다|이죠|죠|네요|이네요|쪽|별)){0,3}")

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


def is_loan(t: dict) -> bool:
    """저절로 들어온 용어가 우리말처럼 쓰는 외래어인가 (받아쓰기 힌트로도 주지 않는다)"""
    return t.get("source") == "ai" and (t["term"].lower() in LOAN_EN or any(
        m.replace(" ", "") in LOAN_KO for m in t.get("misheard_as") or []))


def candidates(terms: list[dict]) -> list[tuple[str, str, str, int, bool, bool]]:
    """(용어, 후보, 후보 자모, 허용 편집 거리, 제안만 하나, 낱말 단위로만 찾나). 3음절 이하 후보는 정확히 같을 때만 바꾼다.
    자모 1개 차이를 허용했더니 "많이 모(여)", "마이미"를 MIMO(마이모)로 바꿨다.
    사용자가 되돌린 표기(keep_forms)는 빼고, 흔한 한국어 단어(COMMON_KO)는 제안만 한다.
    저절로 들어온 용어는 보통 영어 낱말이거나 표기가 우리말처럼 쓰는 외래어(LOAN_KO)면 제안만 한다.
    사용자가 기억시킨 표기(user_forms)는 똑같은 글자를 낱말 단위로만 바꾼다 (영문 표기도 됨)"""
    out = set()
    for t in terms:
        keep = {k.replace(" ", "") for k in t.get("keep_forms") or []}
        user = {u.replace(" ", "") for u in t.get("user_forms") or []}
        ai = t.get("source") == "ai"
        for c in _spell(t["term"]) + [m for m in t.get("misheard_as") or [] if HANGUL.search(m) or m.replace(" ", "") in user]:
            c = c.replace(" ", "")
            if len(c) >= 2 and c not in keep:
                j, mine = jamo(c), c in user
                sug = c in COMMON_KO or (ai and not mine and (c in LOAN_KO or PLAIN_WORD.fullmatch(t["term"]) is not None))
                out.add((t["term"], c, j, 0 if len(c) <= 3 or mine else int(0.2 * len(j)), sug, mine))
    return sorted(out, key=lambda x: -len(x[1]))


def _whole_word(text: str, a: int, b: int) -> bool:
    """text[a:b]가 낱말 하나인가 (한글은 뒤에 조사가 붙어도 된다)"""
    if a and (HANGUL.match(text[a - 1]) if HANGUL.match(text[a]) else re.match(r"[A-Za-z0-9-]", text[a - 1])):
        return False
    if HANGUL.match(text[b - 1]):
        return JOSA.fullmatch(re.match("[가-힣]*", text[b:])[0]) is not None
    return not re.match(r"[A-Za-z0-9]|-[A-Za-z0-9]", text[b:])


def fix(text: str, cands) -> tuple[str, list[dict]]:
    syl = [(i, ch) for i, ch in enumerate(text) if not ch.isspace()]  # 띄어쓰기를 뺀 음절과 원래 위치
    s = "".join(ch for _, ch in syl)
    sj = [jamo(ch) for ch in s]
    counts = {cj: [(x, cj.count(x)) for x in set(cj)] for _, _, cj, lim, _, _ in cands if lim}
    hits, pos = [], 0
    while pos < len(s):
        best = None
        for term, c, cj, lim, sug, bound in cands:
            if bound:  # 사용자가 기억시킨 표기: 똑같은 글자가 낱말로 있을 때만
                L = len(c)
                if s[pos:pos + L].lower() == c.lower() and _whole_word(text, syl[pos][0], syl[pos + L - 1][0] + 1) and (
                        best is None or (0, -L) < (best[0], -best[2])):
                    best = (0, term, L, sug, True)
                continue
            for L in (len(c) - 1, len(c)):  # 한 음절 긴 창은 앞 글자(지난"주"케이피아이)까지 먹어서 뺐다
                if L < 2 or pos + L > len(s) or not HANGUL.fullmatch(s[pos]) or not all(
                        HANGUL.fullmatch(ch) for ch in s[pos:pos + L]):
                    continue
                w = "".join(sj[pos:pos + L])
                # 편집 거리는 느려서 먼저 거른다: 길이 차이, 정확히 같아야 하는 후보, 한쪽에만 있는 자모 수
                if abs(len(w) - len(cj)) > lim or (not lim and w != cj):
                    continue
                if lim and len(cj) - sum(min(w.count(x), k) for x, k in counts[cj]) > lim:
                    continue
                d = _edit(w, cj) if lim else 0
                if d <= lim and (best is None or (d / len(cj), -L) < (best[0], -best[2])):
                    best = (d / len(cj), term, L, sug, False)
        if best:
            hits.append({"pos": pos, "len": best[2], "from": s[pos:pos + best[2]], "to": best[1],
                         **({"suggest": True} if best[3] else {}), **({"bound": True} if best[4] else {})})
            pos += best[2]
        else:
            pos += 1
    out = text
    for h in reversed([h for h in hits if not h.get("suggest")]):
        a, b = syl[h["pos"]][0], syl[h["pos"] + h["len"] - 1][0] + 1
        # 한글을 영문으로 바꿀 때만 앞뒤를 띄운다 ("프로그에서는" → "프로브에서는")
        pad = " " if HANGUL.search(h["from"]) and not HANGUL.search(h["to"]) else ""
        out = out[:a] + pad + h["to"] + pad + out[b:]
    return re.sub(r" +", " ", out).strip(), hits


def _entry(line, h: dict) -> dict:
    return {"line": line, "from": h["from"], "to": h["to"], **{k: True for k in ("suggest", "bound") if h.get(k)}}


# 미리 보기에만 쓰는 넓은 제안: 용어와 글자가 비슷한 낱말 ("S-PROOVE" → "S-Probe", "프로그" → 용어집의 "프로브"). 저절로 바꾸지 않는다
NEAR_LATIN = 0.75
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*|[가-힣]+")


def near(text: str, terms: list[dict]) -> list[dict]:
    known = {t["term"].lower() for t in terms}
    out = []
    for m in _TOKEN.finditer(text):
        w, best = m[0], None
        for t in terms:
            term = t["term"]
            keep = {k.lower() for k in t.get("keep_forms") or []}
            if HANGUL.match(w):
                n = len(term)
                if n < 3 or not re.fullmatch("[가-힣]+", term) or w.startswith(term):
                    continue
                for L in (n, n + 1, n - 1):
                    src = w[:L]
                    if len(src) < L or L < 3 or src in keep or src in COMMON_KO or not JOSA.fullmatch(w[L:]):
                        continue
                    if _edit(jamo(src), jamo(term)) == 1:
                        best = (1, src, term)
                        break
            elif len(w) >= 5 and len(term) >= 5 and re.fullmatch(r"[A-Za-z0-9-]+", term) and w.lower() not in known | keep:
                r = difflib.SequenceMatcher(None, w.lower().replace("-", ""), term.lower().replace("-", ""), autojunk=False).ratio()
                if w[0].lower() == term[0].lower() and r >= NEAR_LATIN and (best is None or r > best[0]):
                    best = (r, w, term)
        if best:
            out.append({"from": best[1], "to": best[2], "start": m.start(), "end": m.start() + len(best[1]),
                        "suggest": True, "bound": True, "near": True})
    return out


def review(result: dict, terms: list[dict]) -> list[dict]:
    """지금 용어집으로 글자만 훑어 바꿀 곳을 찾는다 (결과는 바꾸지 않는다). 줄마다 같은 바꾸기는 하나로 묶는다:
    {line, from, to, n(그 줄의 횟수), suggest?, near?, before, after(첫 곳의 앞뒤 글)}"""
    cands, out = candidates(terms), []
    for i, ln in enumerate(result.get("lines") or []):
        text = ln["text"]
        pos = [k for k, ch in enumerate(text) if not ch.isspace()]
        hits = [{**h, "start": pos[h["pos"]], "end": pos[h["pos"] + h["len"] - 1] + 1} for h in fix(text, cands)[1]]
        hits += [h for h in near(text, terms) if all(h["end"] <= x["start"] or h["start"] >= x["end"] for x in hits)]
        seen: dict[tuple, dict] = {}
        for h in sorted(hits, key=lambda h: h["start"]):
            k = (h["from"], h["to"])
            if k in seen:
                seen[k]["n"] += 1
                continue
            seen[k] = {"line": i, "from": h["from"], "to": h["to"], "n": 1, "before": text[max(0, h["start"] - 25):h["start"]],
                       "after": text[h["end"]:h["end"] + 25], **{x: True for x in ("suggest", "bound", "near") if h.get(x)}}
        out += seen.values()
    return out


def _pair(to: str, src: str, bound: bool) -> tuple:
    return (to, src, jamo(src), 0, False, bound)


def apply_picks(result: dict, picks: set[tuple[int, str, str]], terms: list[dict]) -> int:
    """미리 보기에서 고른 것(줄, 원래 표기, 용어)만 바꾼다. 바꾼 기록은 저절로 바꾼 것과 같이 남아 하나씩 되돌릴 수 있다.
    바꾼 곳 수를 돌려준다"""
    log = result.setdefault("glossary_fix", None) or []
    orig = result.setdefault("line_original", None) or {}
    rows = [r for r in review(result, terms) if (r["line"], r["from"], r["to"]) in picks]
    count = 0
    for i in sorted({r["line"] for r in rows}):
        ln, mine = result["lines"][i], [r for r in rows if r["line"] == i]
        text, hits = fix(ln["text"], sorted((_pair(r["to"], r["from"], bool(r.get("bound"))) for r in mine), key=lambda x: -len(x[1])))
        if not hits:
            continue
        if str(i) not in orig and not any(f.get("line") == i for f in log):
            orig[str(i)] = ln["text"]
        pairs = {(r["from"], r["to"]) for r in mine}
        log = [f for f in log if not (f.get("suggest") and f.get("line") == i and (f["from"], f["to"]) in pairs)]
        log += [_entry(i, h) for h in hits]
        ln["text"] = text
        count += len(hits)
    result["glossary_fix"], result["line_original"] = sorted(log, key=lambda f: -1 if f.get("line") is None else f["line"]), orig
    result["text"] = " ".join(x["text"] for x in result["lines"])
    return count


# ---------- 줄 글 직접 고치기 ----------
def edit_line(result: dict, line: int, text: str, tr: str | None = None) -> None:
    """줄 글(과 번역)을 사용자가 쓴 글로 바꾼다. 처음 고치기 전 글과 용어 바꾸기 기록은 before_edit에 남겨 되돌릴 수 있다.
    직접 고친 줄에서는 용어 표시를 뗀다 (되돌리기를 누르면 고친 글이 원래 글로 다시 만들어지므로)"""
    ln = result["lines"][line]
    log, orig = result.get("glossary_fix") or [], result.get("line_original") or {}
    ln.setdefault("before_edit", {"text": ln["text"], "tr": ln.get("tr"), "fix": [f for f in log if f.get("line") == line],
                                  "original": orig.get(str(line))})
    ln["text"] = text
    if tr is not None and "tr" in ln:
        ln["tr"] = tr
    result["glossary_fix"] = [f for f in log if f.get("line") != line]
    orig.pop(str(line), None)
    result["line_original"] = orig
    result["text"] = " ".join(x["text"] for x in result["lines"])


def unedit_line(result: dict, line: int) -> bool:
    ln = result["lines"][line]
    b = ln.pop("before_edit", None)
    if b is None:
        return False
    ln["text"] = b["text"]
    if b.get("tr") is not None:
        ln["tr"] = b["tr"]
    log = [f for f in result.get("glossary_fix") or [] if f.get("line") != line] + [{**f, "line": line} for f in b["fix"]]  # 그 사이 줄이 나뉘거나 합쳐져 번호가 밀렸을 수 있다
    result["glossary_fix"] = sorted(log, key=lambda f: -1 if f.get("line") is None else f["line"])
    orig = result.get("line_original") or {}
    orig.pop(str(line), None)
    if b.get("original") is not None:
        orig[str(line)] = b["original"]
    result["line_original"] = orig
    result["text"] = " ".join(x["text"] for x in result["lines"])
    return True


def carry_edits(old: dict, new: dict) -> None:
    """화자 수를 바꿔 줄을 다시 만들었을 때, 시각이 그대로인 줄은 앞서 고친 글·용어 바꾸기를 그대로 이어받는다"""
    where = {(ln["start"], ln["end"]): i for i, ln in enumerate(old.get("lines") or [])}
    log, orig = new.get("glossary_fix") or [], dict(new.get("line_original") or {})
    old_log, old_orig = old.get("glossary_fix") or [], old.get("line_original") or {}
    for i, ln in enumerate(new["lines"]):
        j = where.get((ln["start"], ln["end"]))
        if j is None:
            continue
        src = old["lines"][j]
        ln.update({k: src[k] for k in ("text", "tr", "tr_lang", "before_edit") if k in src})
        log = [f for f in log if f.get("line") != i] + [{**f, "line": i} for f in old_log if f.get("line") == j]
        orig.pop(str(i), None)
        if str(j) in old_orig:
            orig[str(i)] = old_orig[str(j)]
    new["glossary_fix"], new["line_original"] = sorted(log, key=lambda f: -1 if f.get("line") is None else f["line"]), orig
    new["text"] = " ".join(x["text"] for x in new["lines"])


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
        pairs = {(f["to"], f["from"], bool(f.get("bound"))) for f in keep if f.get("line") == line and not f.get("suggest")}
        ln["text"], _ = fix(base, [_pair(*p) for p in sorted(pairs, key=lambda x: -len(x[1]))])
    elif action == "revert":
        # 원래 글이 있을 때처럼 이 줄의 같은 표기는 모두 함께 바꾼다 (한 곳을 눌러도 줄 전체)
        ln["text"] = re.sub(rf"(?<!\S){re.escape(dst)}(?!\S)", src, ln["text"])
    elif action == "apply":
        ln["text"] = re.sub(r"\s*".join(map(re.escape, src)), f" {dst} ", ln["text"])
        ln["text"] = re.sub(r" +", " ", ln["text"]).strip()
    result["glossary_fix"] = keep
    result["text"] = " ".join(x["text"] for x in result["lines"])
    return len(mine)
