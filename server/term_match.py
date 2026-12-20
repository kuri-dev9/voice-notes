"""실시간 번역용 용어 찾기 (TongHae bench/glossary.py를 우리 용어집 형식에 맞춰 옮김).

- 정확 일치: 용어, 잘못 받아쓴 표기(misheard_as), 사용자가 기억시킨 표기(user_forms), 약어의 한글 읽기(glossary_fix._spell)를
  하나의 Aho-Corasick 자동자에 넣고 문장에서 한 번에 찾는다. 겹치면 왼쪽부터 가장 긴 것.
- 정규화: NFKC + casefold, 공백·하이픈·점·가운뎃점·밑줄·슬래시는 지운다 ("S-GW" = "SGW" = "s gw").
- 경계: 라틴 글자 안쪽("UE" in "QUEUE")은 버린다(뒤 숫자·복수형 s는 인정). 짧은 대문자 약어는 대소문자를 가린다("my son"은 SON 아님).
  한글은 앞이 한글이면 버리고, 뒤가 한글이면 조사·하다/되다 활용일 때만 인정한다. 가타카나는 앞뒤가 가타카나면 버린다(5자 이상은 복합어로 인정).
- 발음 유사 일치(우리가 더함, TongHae에는 아직 없음): 일본어 가타카나 덩어리를 로마자로 바꿔 자음 뼈대가 영문 용어와 같으면 후보로 낸다
  ("ボルテ" → borute → brt = VoLTE의 brt). 정확 일치보다 약해서 프롬프트에 "일 수 있음"으로만 넣는다.
- 숨은 뜻(⚠): 일본어 회의 표현 몇 개(TongHae glossary_biz.csv의 회의·조직 범주)는 번역문과 따로 화면에 짧게 알린다.
- 금액: server/amounts.py
사용자 용어집 파일은 읽기만 한다.
"""
import re
import unicodedata
from collections import deque

from server import amounts, glossary_fix

DROP = set(" \t-_.・·‧/")
JOSA = sorted(("가 이 은 는 을 를 로 으로 와 과 의 에 에서 도 만 랑 하고 처럼 보다 까지 부터 "
               "인 이고 이며 였 이었 이라 라 이라고 라고 이나 나 들 요 마다 만큼 께 한테 "
               "입니다 입니까 입니다만 이에요 예요 이죠 죠").split(), key=len, reverse=True)
VERB_SUFFIX = tuple("하 한 할 함 합 해 했 되 된 될 됨 됐 돼".split())
KO_ALLOWED = tuple(JOSA) + VERB_SUFFIX
KATA_COMPOUND_MIN = 5
MAX_TERMS = 5        # 프롬프트에 넣는 용어 수
NUANCE_SHOW = 2      # 화면에 기본으로 보이는 숨은 뜻 수

# 숨은 뜻: (id, 한국어 표기, 일본어 표기들, 노트). TongHae glossary_biz.csv B062~B086 (회의·조직 범주, 노트가 있는 것)
NUANCE = [
    ("B062", "윗선", ["上長", "上の者"], "'上の者と相談します'는 현장에 결정권이 없다는 신호"),
    ("B070", "검토하겠습니다", ["検討します", "検討いたします", "検討させていただきます"], "문맥에 따라 완곡한 보류나 거절이며 확답이 아니다"),
    ("B071", "긍정적으로 검토", ["前向きに検討"], "호의적이지만 확약은 아니다"),
    ("B072", "가져가서 검토", ["持ち帰って検討", "持ち帰ります", "持ち帰らせて", "持ち帰って"], "현장 결정권이 없고 사내 결재가 필요하다는 신호"),
    ("B073", "어렵습니다", ["難しい", "難しいです", "厳しい", "厳しいです"], "'難しいです'는 사실상 정중한 거절인 경우가 많다"),
    ("B074", "상의드리고 싶습니다", ["ご相談させてください", "相談させてください", "ご相談させていただきたく"], "완곡한 요청이나 조건 변경 제안의 시작인 경우가 많다"),
    ("B075", "양해 부탁드립니다", ["ご了承ください", "ご了承いただけますと"], "동의를 구하는 말이 아니라 사실상 통보"),
    ("B076", "조정 중", ["調整中"], "아직 확정되지 않았다는 뜻"),
    ("B077", "미정", ["未定"], "아직 정해지지 않았다는 뜻"),
    ("B078", "조건부", ["条件付き", "を前提に", "前提として"], "조건이 붙어 있어 아직 확정이 아니다"),
    ("B079", "원칙적으로", ["原則として"], "예외 여지가 있다는 뜻"),
    ("B080", "가능하면", ["できれば", "可能であれば"], "사실상 요청"),
    ("B081", "기본적으로는", ["基本的には"], "예외가 있다는 신호"),
    ("B082", "확인차 여쭙니다", ["念のため確認", "念のため"], "이견이 있다는 신호일 수 있다"),
    ("B086", "공유드리겠습니다", ["共有いたします", "共有します"], "회의에서 展開는 '배포·공유'라는 뜻('전개' 아님)"),
]
NUANCE_PRIORITY = ("B073", "B070", "B072", "B078", "B071", "B062")  # 거절·보류·조건 신호 먼저


def _is_latin_alnum(ch):
    return ch.isascii() and ch.isalnum()


def _is_hangul(ch):
    return "가" <= ch <= "힣" or "ᄀ" <= ch <= "ᇿ" or "㄰" <= ch <= "㆏"


def _is_katakana(ch):
    ch = unicodedata.normalize("NFKC", ch)[:1]
    return ("゠" <= ch <= "ヿ" and ch != "・") or "ㇰ" <= ch <= "ㇿ"


def normalize(text):
    """정규화 글자와, 정규화 글자 → 원문 위치 대응표"""
    out, idx = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).casefold():
            if c in DROP:
                continue
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def _strip_sep(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s) if c not in DROP)


def is_case_sensitive(surface):
    """구분자 없는 짧은 대문자 약어(2~4자, 'SON', 'eNB')와 철자 읽기('S O N')는 대소문자를 가린다"""
    s = unicodedata.normalize("NFKC", surface)
    if not s.isascii():
        return False
    toks = [t for t in re.split(r"[ \t\-_./]+", s) if t]
    if len(toks) >= 2 and all(len(t) == 1 for t in toks):
        return all(t.isupper() or t.isdigit() for t in toks)
    if any(c in DROP for c in s) or not (2 <= len(s) <= 4) or not s.isalnum():
        return False
    return any(c.isupper() for c in s)


class AhoCorasick:
    def __init__(self):
        self.goto, self.fail, self.out = [{}], [0], [[]]

    def add(self, pattern, payload):
        node = 0
        for ch in pattern:
            nxt = self.goto[node].get(ch)
            if nxt is None:
                nxt = len(self.goto)
                self.goto[node][ch] = nxt
                self.goto.append({})
                self.fail.append(0)
                self.out.append([])
            node = nxt
        self.out[node].append((len(pattern), payload))

    def build(self):
        q = deque(self.goto[0].values())
        while q:
            r = q.popleft()
            for ch, s in self.goto[r].items():
                q.append(s)
                f = self.fail[r]
                while f and ch not in self.goto[f]:
                    f = self.fail[f]
                self.fail[s] = self.goto[f].get(ch, 0)
                self.out[s] = self.out[s] + self.out[self.fail[s]]

    def iter(self, text):
        node = 0
        for i, ch in enumerate(text):
            while node and ch not in self.goto[node]:
                node = self.fail[node]
            node = self.goto[node].get(ch, 0)
            for ln, payload in self.out[node]:
                yield i - ln + 1, i + 1, payload


# ---------- 발음 유사 (가타카나 → 로마자 → 자음 뼈대) ----------
_KANA = dict(zip(
    "アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン"
    "ガギグゲゴザジズゼゾダヂヅデドバビブベボパピプペポヴ",
    "a i u e o ka ki ku ke ko sa shi su se so ta chi tsu te to na ni nu ne no ha hi fu he ho ma mi mu me mo "
    "ya yu yo ra ri ru re ro wa o n ga gi gu ge go za ji zu ze zo da ji zu de do ba bi bu be bo pa pi pu pe po vu".split()))
_SMALL = {"ャ": "ya", "ュ": "yu", "ョ": "yo", "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o"}
KATA_RUN = re.compile(r"[ァ-ヴー]{3,}")


def kana_romaji(s):
    out = ""
    for ch in s:
        if ch in _SMALL and out:
            out = (out[:-1] if out[-1] in "aiueo" else out) + _SMALL[ch]  # キャ → kya, フィ → fi
            if out.endswith(("iya", "iyu", "iyo")):
                out = out[:-3] + "y" + out[-1]
        elif ch == "ッ":
            out += "q"  # 다음 자음을 겹친다 (뼈대에서는 지운다)
        elif ch != "ー":
            out += _KANA.get(ch, "")
    return out


def skeleton(s):
    """자음 뼈대. 일본어식 읽기에서 생기는 차이(v→b, l→r, th→s, c/q→k, ph→f, 겹자음)를 맞춘다"""
    s = s.lower()
    for a, b in (("ph", "f"), ("th", "s"), ("ch", "c"), ("sh", "s"), ("ts", "t"), ("v", "b"), ("l", "r"), ("c", "k"), ("q", ""), ("x", "ks")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z]", "", s)
    s = re.sub(r"[aeiouy]", "", s)
    return re.sub(r"(.)\1+", r"\1", s)


class Matcher:
    """terms: 용어집 terms ([{term, misheard_as[], user_forms[], keep_forms[]}]). 만들 때 한 번 자동자를 짓는다"""

    def __init__(self, terms: list[dict], nuance: bool = True):
        self.ac = AhoCorasick()
        self.n_patterns = 0
        seen = set()

        def add(tid, term, kind, s, note=""):
            norm, _ = normalize(s)
            if len(norm) < 2:
                return
            cs = is_case_sensitive(s)
            key = (norm, cs and _strip_sep(s))
            if key in seen:
                return
            seen.add(key)
            self.ac.add(norm, (tid, term, kind, cs, _strip_sep(s), note))
            self.n_patterns += 1

        self.sound: list[tuple[str, str]] = []  # (영문 용어, 자음 뼈대)
        for t in terms or []:
            term = (t.get("term") or "").strip()
            if not term:
                continue
            keep = {k.replace(" ", "") for k in t.get("keep_forms") or []}
            add(term, term, "term", term)
            for v in [*(t.get("user_forms") or []), *(t.get("misheard_as") or [])]:
                if v.replace(" ", "") not in keep:
                    add(term, term, "heard", v)
            if re.fullmatch(r"[A-Za-z0-9\-]{2,8}", term):
                for v in glossary_fix._spell(term):  # "브이오엘티이" 같은 한글 읽기
                    if v.replace(" ", "") not in keep:
                        add(term, term, "spoken", v)
            if re.fullmatch(r"[A-Za-z][A-Za-z\- ]{2,}", term):
                sk = skeleton(term)
                if len(sk) >= 3:
                    self.sound.append((term, sk))
        if nuance:
            for tid, ko, surfaces, note in NUANCE:
                for s in surfaces:
                    add(tid, ko, "nuance", s, note)
        self.ac.build()

    def _accept(self, text, norm, s, e, os_, oe, payload):
        _tid, _term, _kind, cs, raw, _note = payload
        first, last = text[os_], text[oe - 1]
        if cs:
            got = _strip_sep(text[os_:oe])
            if got != raw and got != raw.upper():
                return False
        if _is_latin_alnum(norm[s]) and os_ > 0 and _is_latin_alnum(text[os_ - 1]):
            return False
        if _is_latin_alnum(norm[e - 1]) and oe < len(text) and _is_latin_alnum(text[oe]):
            nxt = text[oe:oe + 3]
            after = lambda k: text[oe + k:oe + k + 1]
            ok = (norm[e - 1].isalpha() and text[oe].isdigit()
                  or (last.isupper() and nxt[:1] == "s" and not _is_latin_alnum(after(1) or " "))
                  or (e - s >= 4 and norm[e - 1].isalpha() and (nxt[:1] == "s" or nxt[:2] == "es")
                      and not _is_latin_alnum(after(1 if nxt[:1] == "s" else 2) or " ")))
            if not ok:
                return False
        if _is_hangul(first) and os_ > 0 and _is_hangul(text[os_ - 1]):
            return False
        if _is_hangul(last) and oe < len(text) and _is_hangul(text[oe]) and not text[oe:].startswith(KO_ALLOWED):
            return False
        if _is_katakana(first) and os_ > 0 and _is_katakana(text[os_ - 1]):
            return False
        if _is_katakana(last) and oe < len(text) and _is_katakana(text[oe]) and len(raw) < KATA_COMPOUND_MIN:
            return False
        return True

    def find(self, text: str) -> list[dict]:
        """왼쪽-최장, 겹침 없음. [{term, kind(term|heard|spoken|nuance), surface, start, end, note?, id?}]"""
        norm, idx = normalize(text)
        cands = []
        for s, e, payload in self.ac.iter(norm):
            os_, oe = idx[s], idx[e - 1] + 1
            if self._accept(text, norm, s, e, os_, oe, payload):
                cands.append((os_, oe, payload))
        cands.sort(key=lambda c: (c[0], -(c[1] - c[0])))
        hits, last_end = [], -1
        for os_, oe, (tid, term, kind, _cs, _raw, note) in cands:
            if os_ < last_end:
                continue
            hits.append({"id": tid, "term": term, "kind": kind, "surface": text[os_:oe], "start": os_, "end": oe,
                         **({"note": note} if note else {})})
            last_end = oe
        return hits

    def find_sound(self, text: str, hits: list[dict]) -> list[dict]:
        """가타카나 덩어리의 자음 뼈대가 영문 용어와 같으면 후보 (정확 일치로 이미 덮인 곳은 뺀다)"""
        out = []
        for m in KATA_RUN.finditer(text):
            if any(h["start"] < m.end() and m.start() < h["end"] for h in hits):
                continue
            sk = skeleton(kana_romaji(m.group()))
            for term, tsk in self.sound:
                if sk == tsk and sk[:1] == tsk[:1]:
                    out.append({"id": term, "term": term, "kind": "sound", "surface": m.group(), "start": m.start(), "end": m.end()})
                    break
        return out

    def correct(self, text: str) -> dict:
        """번역 한 줄에 넣을 것: terms(용어 최대 MAX_TERMS), amounts(금액), nuance(숨은 뜻, 우선순위 순)"""
        hits = self.find(text)
        hits += self.find_sound(text, hits)
        terms, nuance = [], []
        for h in hits:
            if h["kind"] == "nuance":
                if h["id"] not in [n["id"] for n in nuance]:
                    nuance.append({"id": h["id"], "term": h["surface"], "ko": h["term"], "note": h["note"]})
            elif h["term"] not in [t["term"] for t in terms]:
                terms.append(h)
        rank = {tid: i for i, tid in enumerate(NUANCE_PRIORITY)}
        nuance.sort(key=lambda n: rank.get(n["id"], len(rank)))
        return {"terms": terms[:MAX_TERMS], "amounts": amounts.find_amounts(text), "nuance": nuance}
