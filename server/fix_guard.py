"""받아쓰기 보정 안전장치: LLM이 고친 것 중 소리가 비슷한 단어 바꿈만 받아들인다 (의존 패키지 없음, 시험 도구도 같이 씀).

LLM에게 "잘못 들은 단어만 고쳐라"라고 해도 "목요일"을 "금요일"로 바꾸거나 짧은 조각을 보고 말을 지어냈다.
그래서 단어 단위로 맞대어, 바뀐 부분이 원래 글과 소리(한글은 자모, 영어는 글자)로 충분히 닮았을 때만 받아들인다.
단어를 통째로 넣거나 빼는 것은 버린다.
"""
import difflib

MIN_CHARS = 4     # 글자(문자·숫자)가 이보다 적은 조각은 고치지 않는다
MIN_SIM = 0.6     # 바뀐 부분이 원래와 이만큼 닮아야 받아들인다 (자모·글자 SequenceMatcher 비율)

_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"


def letters(s: str) -> str:
    return "".join(c.lower() for c in s if c.isalnum())


def sound(s: str) -> str:
    """비교용 소리 글자: 한글 음절은 자모로 풀고(받침 ㅇ은 뺀다: '같이'/'가치'처럼 이어 읽힘), 나머지는 소문자"""
    out = []
    for c in letters(s):
        k = ord(c) - 0xAC00
        if 0 <= k < 11172:
            out += [_CHO[k // 588], _JUNG[(k % 588) // 28]]
            j = _JONG[k % 28]
            if j.strip():
                out.append(j)
        else:
            out.append(c)
    return "".join(out).replace("ㅇ", "")


def similar(a: str, b: str) -> float:
    x, y = sound(a), sound(b)
    if x == y:
        return 1.0
    return difflib.SequenceMatcher(None, x, y, autojunk=False).ratio()


def guard(orig: str, fixed: str, min_sim: float = MIN_SIM) -> tuple[str, list[list[str]]]:
    """(받아들인 글, [[원래, 고친 것]...])"""
    if len(letters(orig)) < MIN_CHARS or not fixed:
        return orig, []
    a, b = orig.split(), fixed.split()
    out, changes = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "replace":
            x, y = " ".join(a[i1:i2]), " ".join(b[j1:j2])
            if letters(x) == letters(y) or similar(x, y) >= min_sim:
                out += b[j1:j2]
                if letters(x) != letters(y):
                    changes.append([x, y])
                continue
        if op != "insert":
            out += a[i1:i2]  # equal, delete(빼기는 버린다), 받아들이지 않은 replace
    return " ".join(out), changes


def apply(orig: str, fixes, min_sim: float = MIN_SIM) -> tuple[str, list[list[str]]]:
    """LLM이 고르라고 한 [[잘못 들은 말, 바른 말]...]를 받아쓴 글에 적용한다. 원문에 그대로 있고, 소리가 닮은 것만.
    (고친 글 전체를 다시 쓰게 하면 출력이 두 배가 되어 번역이 늦었다) → (고친 글, 받아들인 [[원래, 고친 것]...])"""
    if len(letters(orig)) < MIN_CHARS or not isinstance(fixes, list):
        return orig, []
    text, changes = orig, []
    for f in fixes:
        if not (isinstance(f, (list, tuple)) and len(f) == 2 and all(isinstance(x, str) for x in f)):
            continue
        a, b = f[0].strip(), f[1].strip()
        if not a or not b or letters(a) == letters(b) or a not in text or similar(a, b) < min_sim:
            continue
        text = text.replace(a, b, 1)
        changes.append([a, b])
    return text, changes
