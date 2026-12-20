"""금액·수량 표현 규칙. TongHae bench/amounts.py를 그대로 옮겼다 (실시간 번역의 "금액:" 줄).

1글자 단위(万·億·円·만·억·원·엔)는 용어 표기로 쓰지 않는다. 대신 "숫자에 붙은 단위·통화"만 잡고
값을 계산해 번역 단계로 넘긴다.

결과: {text, start, end, min, max, approx, currency, kind, ids, value}
  - kind: "money"(통화 있음) / "count"(통화 없음: 1万人, 300万台)
  - 범위 "100~200万円" -> min 1000000, max 2000000 (뒤쪽 단위·통화를 앞 숫자에도 적용)
  - 어림 "数百万円" -> approx=True, min 1000000, max 9000000
  - value: 범위·어림이 아니면 그 값, 아니면 None

숫자: 아라비아(쉼표·소수점), 한자 숫자(〇一~九), 자리 단위(十百千 / 십백천), 큰 단위(万億兆 / 만억조),
      어림(数·수 + 十百千/십백천). 아라비아·한자·한글 혼용 가능(3千, 3천, 3억5천만, 1億2000万).
통화: 뒤(円 엔 원 ドル 달러 yen won dollar(s) JPY KRW USD) 또는 앞(¥ ￥ $ ₩, JPY/KRW/USD).
영어 단위: million billion trillion (mn bn). 통화가 있을 때만 M/B/K 약자(“$1.2M”).
잡는 조건: 큰 단위(万億兆만억조·million…)나 통화가 하나라도 있을 것. "3人", "第3四半期", 날짜, 전화번호는 제외.
한글 단위·통화로 끝나고 뒤에 한글이 붙으면 glossary 와 같은 한글 경계 규칙(조사·이다·하다 활용 + 금액용 '짜리')을 쓴다.
"""
import re
from decimal import Decimal

ARABIC = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
KD = "〇一二三四五六七八九"
SMALL = {"十": 10, "百": 100, "千": 1000, "십": 10, "백": 100, "천": 1000}
BIG = {"万": 10**4, "만": 10**4, "億": 10**8, "억": 10**8, "兆": 10**12, "조": 10**12}
EN_UNIT = {"million": 10**6, "mn": 10**6, "m": 10**6, "billion": 10**9, "bn": 10**9, "b": 10**9,
           "trillion": 10**12, "k": 10**3}

ATOM = rf"(?:{ARABIC}|[{KD}]+|(?:数|수)(?=[十百千십백천]))"
RUN = (rf"(?:{ATOM}|[十百千])"
       rf"(?:{ATOM}|[十百千십백천万億兆만억조]|\s(?=[\d{KD}十百千数수]))*")
PRE_CUR = r"(?:(?P<sym>[¥￥$₩])\s?|(?P<code>USD|JPY|KRW)\s?)"
SUF_CUR = r"(?:\s?(?P<cur>円|엔|원|ドル|달러|(?:yen|won|dollars?|JPY|KRW|USD)\b))"
EN_U = r"(?:\s?(?P<enu>million|billion|trillion|mn|bn|[MBK])\b)"
EXPR = re.compile(rf"{PRE_CUR}?(?P<run>{RUN}){EN_U}?{SUF_CUR}?", re.IGNORECASE)
RANGE_SEP = re.compile(r"\s?(?:[~〜～\-－–]|から)\s?")

CUR = {"円": "JPY", "엔": "JPY", "yen": "JPY", "jpy": "JPY", "¥": "JPY", "￥": "JPY",
       "원": "KRW", "won": "KRW", "krw": "KRW", "₩": "KRW",
       "ドル": "USD", "달러": "USD", "dollar": "USD", "dollars": "USD", "usd": "USD", "$": "USD"}
CUR_ID = {"JPY": "B090", "KRW": "B091", "USD": "B092"}
UNIT_ID = {"万": "B087", "만": "B087", "億": "B088", "억": "B088", "million": "B089", "mn": "B089", "m": "B089"}
TOKEN = re.compile(rf"({ARABIC})|([{KD}]+)|(数|수)|([十百千십백천])|([万億兆만억조])|\s")
AMOUNT_SUFFIX = ("짜리", "어치")  # 금액 전용 허용 접미(아키 목록 밖, 에스터 테스트 '1억원짜리')


def _parse_run(run, approx_digit=1):
    """'3억5천만' -> 350000000. 数/수 자리는 approx_digit(최소 1, 최대 9)로 둔다."""
    total = section = Decimal(0)
    cur = None
    for m in TOKEN.finditer(run):
        arabic, kanji, approx, small, big = m.groups()
        if arabic:
            cur = Decimal(arabic.replace(",", ""))
        elif kanji:
            cur = Decimal(int("".join(str(KD.index(c)) for c in kanji)))
        elif approx:
            cur = Decimal(approx_digit)
        elif small:
            section += (cur if cur is not None else 1) * SMALL[small]
            cur = None
        elif big:
            section += cur if cur is not None else 0
            total += (section or 1) * BIG[big]
            section, cur = Decimal(0), None
    return total + section + (cur or 0)


def _units(run):
    return re.findall(r"[万億兆만억조]", run)


def _ko_tail_ok(text, end):
    from server.term_match import KO_ALLOWED, _is_hangul
    if end <= 0 or not _is_hangul(text[end - 1]) or end >= len(text) or not _is_hangul(text[end]):
        return True
    return text[end:].startswith(KO_ALLOWED + AMOUNT_SUFFIX)


def _num(v):
    return int(v) if v == v.to_integral_value() else float(v)


def _scan(text):
    """원시 후보: 숫자 덩어리마다 (start, end, run, enu, currency)."""
    out = []
    for m in EXPR.finditer(text):
        run = m.group("run").rstrip()
        start = m.start()
        sym, code = m.group("sym"), m.group("code")
        if not sym and not code and start > 0 and text[start - 1].isascii() and text[start - 1].isalnum():
            continue  # T3410, SIB1, X2 같은 이름의 일부
        enu = (m.group("enu") or "").lower() or None
        cur = sym or code or m.group("cur")
        currency = CUR.get(cur.lower() if cur and cur.isascii() else cur) if cur else None
        end = m.end()
        if enu in ("m", "b", "k") and not currency:  # 약자 단위(M/B/K)는 통화가 있을 때만
            enu, end = None, m.start("run") + len(run)
        out.append({"start": start, "end": end, "run": run, "enu": enu, "currency": currency,
                    "has_suffix_cur": bool(m.group("cur")), "cur_start": m.start("cur") if m.group("cur") else None})
    return out


def find_amounts(text):
    """[{text, start, end, min, max, approx, currency, kind, ids, value}]"""
    cands = _scan(text)
    out, i = [], 0
    while i < len(cands):
        a = cands[i]
        lo_c = hi_c = a
        # 범위: a [~〜-から] b
        if i + 1 < len(cands):
            b = cands[i + 1]
            gap = text[a["end"]:b["start"]]
            if RANGE_SEP.fullmatch(gap):
                hi_c = b
                i += 1
        i += 1
        units = _units(lo_c["run"]) + ([] if hi_c is lo_c else _units(hi_c["run"]))
        currency = hi_c["currency"] or lo_c["currency"]
        enu = hi_c["enu"] or lo_c["enu"]
        if not units and not currency and not enu:  # 숫자뿐(날짜·전화번호·3人)
            continue
        start, end = lo_c["start"], hi_c["end"]
        # 한글 경계: 통화를 떼고 다시, 그래도 안 되면 버림
        if not _ko_tail_ok(text, end):
            if hi_c["has_suffix_cur"] and _units(hi_c["run"]):
                end = hi_c["cur_start"]
                while end > start and text[end - 1] == " ":
                    end -= 1
                currency = lo_c["currency"] if hi_c is not lo_c else None
                if not _ko_tail_ok(text, end):
                    continue
            else:
                continue

        def value(c, d):
            v = _parse_run(c["run"], d)
            if c["enu"] or (c is lo_c and hi_c is not lo_c and hi_c["enu"] and not c["enu"]):
                v *= EN_UNIT[c["enu"] or hi_c["enu"]]
            return v

        approx = "数" in lo_c["run"] + hi_c["run"] or bool(re.search(r"수[십백천]", lo_c["run"] + hi_c["run"]))
        lo, hi = value(lo_c, 1), value(hi_c, 9 if approx else 1)
        if hi_c is not lo_c and not _units(lo_c["run"]) and _units(hi_c["run"]):
            lo *= BIG[_units(hi_c["run"])[-1]]  # "100~200万" : 뒤쪽 단위를 앞 숫자에도
        if hi_c is lo_c and approx:
            hi = value(lo_c, 9)
        ids = {UNIT_ID[u] for u in units if u in UNIT_ID}
        if enu in UNIT_ID:
            ids.add(UNIT_ID[enu])
        if currency:
            ids.add(CUR_ID[currency])
        lo, hi = _num(lo), _num(hi)
        out.append({"text": text[start:end], "start": start, "end": end, "min": lo, "max": hi,
                    "approx": approx, "currency": currency, "kind": "money" if currency else "count",
                    "ids": sorted(ids), "value": lo if lo == hi and not approx else None})
    return out


def describe(a):
    """번역 프롬프트용 한 줄.
    '三十万円 = 300000 JPY' / '100~200万円 = 1000000~2000000 JPY (범위)' /
    '数百万円 ≈ 1000000~9000000 JPY (어림)' / '1万人 = 10000 (수량)'"""
    rng = f"{a['min']}" if a["min"] == a["max"] else f"{a['min']}~{a['max']}"
    cur = f" {a['currency']}" if a["currency"] else ""
    tags = []
    if a["approx"]:
        tags.append("어림")
    elif a["min"] != a["max"]:
        tags.append("범위")
    if a["kind"] == "count":
        tags.append("수량")
    return f"{a['text']} {'≈' if a['approx'] else '='} {rng}{cur}" + (f" ({', '.join(tags)})" if tags else "")


CUR_KO = {"JPY": "엔", "KRW": "원", "USD": "달러"}
_KO_BIG = ((10 ** 12, "조"), (10 ** 8, "억"), (10 ** 4, "만"))
_SU = {1: "십", 2: "백", 3: "천", 4: "만", 5: "십만", 6: "백만", 7: "천만", 8: "억", 9: "십억", 10: "백억",
       11: "천억", 12: "조"}


def ko_number(n):
    """한국어 자막 표기: 300000 → '30만', 350000000 → '3억 5천만', 1200000 → '120만', 1500 → '1500'."""
    n = int(n)
    if n < 10 ** 4:
        return str(n)
    parts = []
    for unit, name in _KO_BIG:
        g, n = divmod(n, unit)
        if g:
            parts.append((f"{g // 1000}천" if g % 1000 == 0 else str(g)) + name)
    if n:
        parts.append(str(n))
    return " ".join(parts)


def ko_label(a):
    """번역 프롬프트용 한국어 표기. '30만 엔' / '100만~200만 엔' / '수백만 엔' / '3억 5천만 원' / '1만'."""
    cur = f" {CUR_KO[a['currency']]}" if a.get("currency") in CUR_KO else ""
    lo, hi = a["min"], a["max"]
    if a["approx"] and lo > 0 and hi == lo * 9:
        k = len(str(int(lo))) - 1
        if str(int(lo)) == "1" + "0" * k and k in _SU:
            return f"수{_SU[k]}{cur}"
    if lo == hi:
        return f"{ko_number(lo)}{cur}"
    return ("약 " if a["approx"] else "") + f"{ko_number(lo)}~{ko_number(hi)}{cur}"
