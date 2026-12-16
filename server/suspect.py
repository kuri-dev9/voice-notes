"""끝난 녹음에서 잘못 받아썼을 수 있는 곳을 찾는다 (화면의 "이상한 부분 표시"). 결과는 바꾸지 않는다.

종류(kind)와 근거:
  garble 같은 말·숫자의 되풀이, 깨진 글자. Whisper가 못 알아들은 소리에서 자주 나온다
  low    확신도가 낮은 낱말(words의 p). p가 없는 예전 녹음은 짧은 구간(segments)의 avg_logprob
  near   용어집 용어와 글자가 비슷한데 다른 말 (glossary_fix.near)
  gap    말소리는 있는데 글자가 없는 긴 구간 (speech: 워커 Silero VAD의 말소리 구간)

기준은 실제 회의 두 개(81분 발표, 멀리서 녹음한 43분 사무실 대화)를 읽고 정했다. 흔한 맞장구·이음말은 맞게 받아써도 확신도가
낮아서(쉼 뒤 첫 낱말) 뺀다. 표시가 글에 그대로 남아 있을 때만 보이므로, 그 글을 고치면 저절로 사라진다.
"""
import re

from server import glossary_fix

WORD_P = 0.35        # 낱말 확신도가 이보다 낮으면
WORD_JOIN = 0.5      # 바로 이어진 낱말은 이만큼이면 같이 묶는다
SEG_LOGPROB = -0.8   # 낱말 확신도가 없는 녹음: 구간 확신도가 이보다 낮으면
SEG_MIN_LETTERS = 5  # 짧은 구간은 같은 창의 값을 물려받아 믿을 수 없다
GAP_SEC, GAP_SPEECH = 4.0, 3.0  # 글자가 빈 길이와 그 안의 말소리 길이
EDGE = 0.3           # 낱말 시각의 오차

# 확신도가 낮아도 표시하지 않는 흔한 말
PLAIN = set("""아 어 음 응 네 예 자 뭐 그 이 저 좀 또 더 한 두 안 못 잘 다 왜 막 딱 쭉 요 걔 걸 게 거 것 수 등 및 네네 예예
그냥 그래서 그러면 그럼 그리고 그런데 근데 그러니까 그니까 그래 그래도 그렇게 그런 그런거 그런거를 그게 그거 그거를 그걸 그건 그것 그것도 거기 거기서 그때 그다음 그다음에
이제 이게 이거 이거는 이거를 이걸 이건 이것 이것도 이런 이런거 이렇게 이렇게는 이래서 여기 여기서 여기는 이쪽 저게 저거 저기 저희 저희가 저희는 저희도 우리 우리가 우리는 제가 저는 나는 내가 내 쪽은
지금 다시 아까 일단 아직 오늘 내일 어제 나중에 먼저 바로 같이 계속 조금 많이 너무 아마 혹시 특히 실제로 현재 어떤 어떻게 무슨 몇 하나 다른 모든 각 전부 약간 진짜 정말 사실 물론 만약 만약에 보통
있는 있어요 있습니다 있고 있어서 있는데 있죠 있다 있으면 없는 없고 없어요 없어서 없죠 하고 하는 하면 해서 해요 합니다 했고 했는데 했어요 하는데 하죠 한번 한다 할 할게요 해야 되는 되고 되면 돼 돼요 됩니다 됐고 되는데 된 될
보면 보시면 때문에 같은데 같아요 같습니다 같은 것도 것은 것이 것을 거는 거를 거고 거고요 거예요 거죠 아니 아니면 아니고 아니요 맞아요 맞습니다 맞죠 알겠습니다 감사합니다 안녕하세요 그렇죠 그쵸 그렇고 이고 아이 쓰는 정도 경우 경우에 때 위해 대해 대해서 통해 통해서""".split())
_HUM = set("네아예응어음자에")
_WORD = re.compile(r"[0-9A-Za-z가-힣぀-ヿ一-鿿]+")


def _letters(s: str) -> str:
    return "".join(_WORD.findall(s))


def garbled(text: str, foreign: bool = False) -> tuple[int, int, str] | None:
    """깨진 글이면 (시작, 끝, 이유)"""
    for m in re.finditer(r"(?<![0-9A-Za-z가-힣])([0-9A-Za-z가-힣]{1,12}(?: [0-9A-Za-z가-힣]{1,12})?)(?:[\s,.!?]+\1(?![0-9A-Za-z가-힣])){2,}", text):
        w = m[1].replace(" ", "")
        n = len(re.findall(re.escape(m[1]), m[0]))
        if set(w) <= _HUM or n < (3 if len(w) != 2 else 4):
            continue
        return m.start(), m.end(), "같은 말이 되풀이돼요"
    m = re.search(r"(?<![\d.,])\d(?:\s*,\s*\d){2,}(?![\d.,]*\d)", text)
    if m:
        d = [int(x) for x in re.findall(r"\d", m[0])]
        if any(b - a != 1 for a, b in zip(d, d[1:])):  # 1, 2, 3처럼 세는 것은 뺀다 (점으로 이은 3.1.2는 버전 번호일 수 있어 안 본다)
            return m.start(), m.end(), "뜻 없는 숫자가 이어져요"
    if not foreign:
        m = re.search(r"\S*(?:[가-힣][A-Za-z]|[ㄱ-ㅎㅏ-ㅣ])\S*", text)
        if m:
            return m.start(), m.end(), "글자가 깨졌어요"
        m = re.search(r"[぀-ヿ一-鿿Ѐ-ӿ฀-๿؀-ۿ]+(?:[ .,、。]*[぀-ヿ一-鿿Ѐ-ӿ฀-๿؀-ۿ]+)*", text)
        if m:
            return m.start(), m.end(), "다른 나라 글자가 섞였어요"
    return None


def _line_words(result: dict) -> list[list[dict]]:
    """줄마다 그 줄을 이루는 낱말 (줄은 낱말을 순서대로 이어 만든 것이라 시각으로 나눈다)"""
    lines, out, i = result["lines"], [[] for _ in result["lines"]], 0
    for w in result.get("words") or []:
        while i + 1 < len(lines) and w["start"] >= lines[i + 1]["start"] - 0.001:
            i += 1
        out[i].append(w)
    return out


def _locate(text: str, piece: str, ratio: float) -> int | None:
    """줄 글에서 piece가 있는 곳. 여러 곳이면 원래 자리(비율)에 가장 가까운 곳. 낱말 가운데는 치지 않는다"""
    best = None
    for m in re.finditer(re.escape(piece), text):
        if m.start() and text[m.start() - 1].isalnum() and piece[0].isalnum():
            continue
        d = abs(m.start() / max(1, len(text)) - ratio)
        if best is None or d < best[0]:
            best = (d, m.start())
    return best and best[1]


def find(result: dict, terms: list[dict], speech: list | None = None) -> list[dict]:
    """[{key, kind, why, line, a, b, start, score}] 심한 것부터. a·b는 줄 글(지금 글) 안의 자리(gap은 a == b)"""
    lines = result.get("lines") or []
    ok, out = set(result.get("suspect_ok") or []), []

    def add(kind, why, i, a, b, start, score):
        key = f"{kind}:{start:.2f}" + (f":{lines[i]['text'][a:b]}" if kind == "near" else "")
        if key not in ok:
            out.append({"key": key, "kind": kind, "why": why, "line": i, "a": a, "b": b, "start": round(start, 2), "score": round(score, 3)})

    by_line = _line_words(result)
    has_p = any("p" in w for ws in by_line for w in ws)
    for i, (ln, ws) in enumerate(zip(lines, by_line)):
        text, total = ln["text"], sum(len(w["word"]) for w in ws) or 1

        def place(group: list[dict]) -> tuple[int, int] | None:
            piece = "".join(w["word"] for w in group).strip()
            before = sum(len(w["word"]) for w in ws[:ws.index(group[0])])
            a = _locate(text, piece, before / total) if piece else None
            return None if a is None else (a, a + len(piece))

        if has_p:
            k = 0
            while k < len(ws):
                w = ws[k]
                if w.get("p", 1) >= WORD_P or _plain(w["word"]):
                    k += 1
                    continue
                g = [w]
                while k + len(g) < len(ws) and ws[k + len(g)].get("p", 1) < WORD_JOIN and not _plain(ws[k + len(g)]["word"]) and len(g) < 6:
                    g.append(ws[k + len(g)])
                at = place(g)
                if at and len(_letters(text[slice(*at)])) >= 2:
                    add("low", "잘 못 알아들었어요", i, *at, w["start"], 1 - min(x.get("p", 1) for x in g) + 0.05 * (len(g) - 1))
                k += len(g)
        near_hits = [h for h in glossary_fix.near(text, terms)]
        for h in near_hits:
            at = h["start"] / max(1, len(text))
            w = ws[min(len(ws) - 1, int(at * len(ws)))] if ws else ln
            add("near", f"용어집의 {h['to']}일 수 있어요", i, h["start"], h["end"], w["start"], 0.9)

    for s in result.get("segments") or []:
        i = max((k for k, ln in enumerate(lines) if ln["start"] <= s["start"] + 0.001), default=None)
        if i is None or s.get("words") == []:
            continue
        ws, text = by_line[i], lines[i]["text"]
        mine = [w for w in ws if s["start"] - 0.01 <= w["start"] < s["end"]]
        if not mine:
            continue
        piece = "".join(w["word"] for w in mine).strip()
        total = sum(len(w["word"]) for w in ws) or 1
        a = _locate(text, piece, sum(len(w["word"]) for w in ws[:ws.index(mine[0])]) / total)
        if a is None:
            continue
        lp, bad = s.get("avg_logprob", 0), garbled(piece, bool(lines[i].get("lang") not in (None, "ko")))
        if bad:
            add("garble", bad[2], i, a + bad[0], a + bad[1], s["start"], 1.2 + max(0, -lp) / 10)
        elif not has_p and lp < SEG_LOGPROB and len(_letters(piece)) >= SEG_MIN_LETTERS and not all(_plain(w["word"]) for w in mine):
            add("low", "잘 못 알아들었어요", i, a, a + len(piece), s["start"], min(1.15, -lp / 2))

    for x, y in result.get("removed") or []:  # 지운 대화의 말소리는 글자가 없는 것이 맞다
        speech = [p for a, b in speech or [] for p in ((a, min(b, x)), (max(a, y), b)) if p[1] > p[0]]
    if speech:
        flat = [(i, k, w) for i, ws in enumerate(by_line) for k, w in enumerate(ws)]
        for (i, k, w), nxt in zip(flat, flat[1:] + [None]):
            end = nxt[2]["start"] if nxt else result.get("duration") or w["end"]
            _gap(add, lines, by_line, speech, i, k, w["end"], end)
        if flat:
            _gap(add, lines, by_line, speech, 0, -1, 0.0, flat[0][2]["start"])

    # 겹치는 표시는 심한 것 하나만
    keep: list[dict] = []
    for x in sorted(out, key=lambda x: -x["score"]):
        if x["kind"] == "gap" or not any(y["line"] == x["line"] and y["kind"] != "gap" and x["a"] < y["b"] and y["a"] < x["b"] for y in keep):
            keep.append(x)
    return keep


def _plain(word: str) -> bool:
    w = _letters(word)
    return len(w) < 1 or w in PLAIN


def _gap(add, lines, by_line, speech, i: int, k: int, a: float, b: float) -> None:
    if b - a < GAP_SEC or lines[i].get("before_edit"):  # 직접 고친 줄은 이미 확인한 것으로 본다
        return
    sp = sum(max(0.0, min(b - EDGE, y) - max(a + EDGE, x)) for x, y in speech if y > a and x < b)
    if sp < GAP_SPEECH:
        return
    text, ws = lines[i]["text"], by_line[i]
    at = 0
    if k >= 0:  # 앞 낱말 바로 뒤
        w = ws[k]["word"].strip()
        p = _locate(text, w, sum(len(x["word"]) for x in ws[:k]) / (sum(len(x["word"]) for x in ws) or 1))
        at = len(text) if k == len(ws) - 1 or p is None else p + len(w)
    add("gap", f"{round(b - a)}초 동안 말소리가 있는데 글자가 없어요", i, at, at, a, 0.7 + min(sp, 20) / 40)
