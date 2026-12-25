"""화자 정리: 화자마다 대표 발언 고르기, 줄의 화자 바꾸기, 줄 나누기·합치기, 다시 묶거나 다시 받아쓴 결과에 직접 정한 화자 이어 붙이기.

모두 결과(result) dict를 그 자리에서 바꾸는 순수 함수다. 저장·되돌리기 기록은 app.py가 맡는다.
사용자가 직접 정한 줄에는 edited가 붙는다. 화자 번호는 다시 묶을 때마다 새로 매겨지므로, 직접 정한 줄은 시각으로,
누구인지는 이름으로(이름이 없으면 그 화자의 다른 줄이 새 결과에서 누구에게 갔는지로) 찾아 다시 입힌다.
"""
import difflib
import hashlib
import re

from server import suspect

SAMPLES = 3                       # 화자마다 보여 줄 대표 발언 수
SAMPLE_MIN, SAMPLE_MAX = 1.5, 10.0  # 대표 발언 길이(초)
EDGE = 0.4                        # 다른 사람 말과 이보다 가까우면 소리가 겹쳤을 수 있다
UNKNOWN = "모르는 목소리"          # 등록한 누구와도 닮지 않은 줄의 이름. 여럿이면 뒤에 번호가 붙는다 (server/voices.py)
_UNKNOWN_N = re.compile(rf"{UNKNOWN}(?: \d+)?")
PIN_SLACK = 0.05                  # 낱말이 직접 정한 구간 안인지 볼 때의 여유(초)


def is_unknown(name) -> bool:
    """"모르는 목소리"나 "모르는 목소리 2"인가 (등록한 사람이 아니라 이번 녹음에서 나뉜 묶음)"""
    return isinstance(name, str) and bool(_UNKNOWN_N.fullmatch(name))


def _by_line(log: list[dict]) -> list[dict]:
    return sorted(log, key=lambda f: -1 if f.get("line") is None else f["line"])


def _retext(result: dict) -> None:
    result["text"] = " ".join(x["text"] for x in result["lines"])
    result["speakers"] = len({ln["speaker"] for ln in result["lines"]})


def rev(lines: list[dict]) -> str:
    """줄 묶음의 지문. 화면이 보던 줄과 지금 줄이 다르면(다른 창에서 바꿈) 줄 번호가 어긋나므로 바꾸지 않는다.
    화자는 넣지 않는다 (여러 줄의 화자를 빠르게 이어서 바꿀 수 있게)"""
    return hashlib.sha1("\n".join(f"{ln['start']}|{ln['text']}" for ln in lines).encode()).hexdigest()[:12]


# ---------- 이름 이어 붙이기 ----------
def _auto(lines: list[dict], n) -> list[dict]:
    """그 화자의 줄 가운데 자동으로 나뉜 줄. 모두 직접 정한 줄이면 그 줄들"""
    mine = [ln for ln in lines if str(ln["speaker"]) == str(n)]
    return [ln for ln in mine if not ln.get("edited")] or mine


def _spans(lines: list[dict]) -> list[list[float]]:
    return [[ln["start"], ln["end"]] for ln in lines]


def name_anchors(entry: dict, lines: list[dict]) -> dict:
    """이름별 기준 구간 {이름: [[시작, 끝], ...]}. 이름을 붙이거나 줄 화자를 바꿀 때의 그 화자 줄 시각을 기억해 두고,
    화자 번호가 바뀔 때마다 이 구간으로 다시 찾는다 (2명으로 합쳤다 다시 나눠도 이름이 돌아오게).
    직접 정한 줄은 따로 다시 입히므로 기준에서 뺀다 (남의 말 묶음에 이름이 통째로 붙지 않게)"""
    anchors = dict(entry.get("speaker_anchors") or {})
    for n, name in (entry.get("speaker_names") or {}).items():
        if name not in anchors and not is_unknown(name):  # 기준 구간이 없는 이름(이전 방식)은 지금 줄로 만든다
            anchors[name] = _spans(_auto(lines, n))
    return anchors


def refresh_anchors(names: dict, anchors: dict, lines: list[dict]) -> dict:
    """지금 화면에 붙어 있는 이름은 지금 줄 시각으로 기준 구간을 새로 잡는다 (붙지 못한 이름의 기준은 그대로 둔다)"""
    out = dict(anchors)
    for n, name in names.items():
        if not is_unknown(name):  # 누구인지 모르는 묶음이라 다시 나눌 때 이어 붙이지 않는다
            out[name] = _spans(_auto(lines, n))
    return {k: v for k, v in out.items() if v}


def _overlaps(spans: list, new_lines: list[dict]) -> dict[int, float]:
    """spans 길이 가운데 새 화자마다 겹치는 비율"""
    total, out = sum(b - a for a, b in spans) or 1e-9, {}
    for ln in new_lines:
        ov = sum(max(0.0, min(b, ln["end"]) - max(a, ln["start"])) for a, b in spans)
        out[ln["speaker"]] = out.get(ln["speaker"], 0.0) + ov / total
    return out


def remap_names(anchors: dict, new_lines: list[dict]) -> tuple[dict, list[str]]:
    """화자 번호가 바뀌었을 때(화자 수 맞추기, 다시 처리) 이름을 기준 구간과 시간이 가장 많이 겹치는 새 화자에게 붙인다.
    기준 구간의 절반 이상이 한 새 화자와 겹칠 때만 붙이고, 아니면 이번에는 붙이지 않는다
    (엉뚱한 사람에게 이름이 붙는 것보다 낫다. 기준 구간은 남겨 둬서 다시 나누면 돌아온다). (새 이름표, 못 붙인 이름)"""
    scores = [(sc, name, new) for name, mine in anchors.items() for new, sc in _overlaps(mine, new_lines).items()]
    out, used = {}, set()
    for sc, name, new in sorted(scores, reverse=True):
        if sc >= 0.5 and name not in used and str(new) not in out:
            out[str(new)] = name
            used.add(name)
    return out, [n for n in anchors if n not in used]


def carry(entry: dict, old: dict, new: dict) -> dict:
    """다시 묶거나 다시 받아쓴 결과(new)에 이름과 직접 정한 줄의 화자를 이어 붙인다. new의 줄을 바꾸고 meta에 쓸 값을 돌려준다.
    용어 고치기(fix_terms) 전에 부른다 (줄 글을 낱말로 다시 만들 수 있다)"""
    old_lines, names0 = old.get("lines") or [], entry.get("speaker_names") or {}
    anchors = name_anchors(entry, old_lines)
    pinned = {ln["speaker"] for ln in old_lines if ln.get("edited")}
    free = {ln["speaker"] for ln in old_lines if not ln.get("edited")}
    by_hand = {names0[str(s)] for s in pinned - free if str(s) in names0}  # 직접 정한 줄로만 된 사람: 새 묶음에 붙이지 않는다
    names, _ = remap_names({k: v for k, v in anchors.items() if k not in by_hand}, new["lines"])

    # 앞 화자 번호 → 새 번호. 직접 정한 줄에 쓸 번호가 없으면 새 화자를 만든다
    where, top = {}, max((ln["speaker"] for ln in new["lines"]), default=0)
    for s in sorted(pinned | free):
        name = names0.get(str(s))
        if name:
            n = next((int(k) for k, v in names.items() if v == name), 0)
        else:
            ov = _overlaps(_spans(_auto(old_lines, s)), new["lines"]) if s in free else {}
            n = max(ov, key=ov.get) if ov else 0
            if n and (ov[n] < 0.5 or str(n) in names):  # 다른 이름이 붙은 사람에게 보내지 않는다
                n = 0
        if not n and s in pinned:
            top = n = top + 1
            if name:
                names[str(n)] = name
        where[s] = n

    lost = _repin(new, [(ln["start"], ln["end"], where[ln["speaker"]], ln) for ln in old_lines if ln.get("edited")])
    _retext(new)
    live = {str(ln["speaker"]) for ln in new["lines"]}
    names = {k: v for k, v in names.items() if k in live}
    return {"speaker_names": names or None, "speaker_anchors": anchors or None,
            "names_dropped": [n for n in anchors if n not in names.values()] or None,
            "pins_lost": [{"start": ln["start"], "text": ln["text"][:60]} for ln in lost] or None}


def number_spans(lines: list[dict]) -> dict[str, list]:
    """화자 번호별 시각. 요약 글의 "화자 N"은 요약을 만들 때의 번호라, 대화를 처음 바꿀 때 남겨 둔다"""
    return {str(n): _spans([ln for ln in lines if ln["speaker"] == n]) for n in sorted({ln["speaker"] for ln in lines})}


def number_map(spans: dict[str, list], lines: list[dict]) -> dict[str, int]:
    """남겨 둔 번호가 지금 몇 번 화자인지 (절반 이상 겹칠 때만)"""
    out = {}
    for k, v in spans.items():
        ov = _overlaps(v, lines)
        n = max(ov, key=ov.get) if ov else 0
        if n and ov[n] >= 0.5:
            out[k] = n
    return out


def _repin(new: dict, pins: list[tuple]) -> list[dict]:
    """직접 정한 구간(시작, 끝, 화자, 원래 줄)을 새 줄에 입힌다. 구간이 줄 가운데면 낱말 자리에서 줄을 나눈다.
    낱말이 하나도 없어 입히지 못한 원래 줄을 돌려준다"""
    if not pins:
        return []
    pins, hit, out = sorted(pins, key=lambda p: p[0]), set(), []
    for ln, ws in zip(new["lines"], suspect._line_words(new)):
        runs: list[tuple] = []  # (구간 번호 | None, 낱말들)
        for w in ws:
            mid = (w["start"] + w["end"]) / 2
            k = next((i for i, p in enumerate(pins) if p[0] <= mid <= p[1]), None)
            if k is None:
                k = next((i for i, p in enumerate(pins) if p[0] - PIN_SLACK <= mid <= p[1] + PIN_SLACK), None)
            if runs and runs[-1][0] == k:
                runs[-1][1].append(w)
            else:
                runs.append((k, [w]))
        hit |= {k for k, _ in runs if k is not None}
        if all(k is None for k, _ in runs):
            out.append(ln)
            continue
        for k, part in runs:
            text = "".join(w["word"] for w in part).strip()
            if text:
                out.append({**ln, "start": round(part[0]["start"], 3), "end": round(part[-1]["end"], 3), "text": text,
                            **({} if k is None else {"speaker": pins[k][2], "edited": True})})
    new["lines"] = out
    return [p[3] for i, p in enumerate(pins) if i not in hit]


# ---------- 줄의 화자 바꾸기 ----------
def assign(result: dict, idx: list[int], speaker: int) -> int:
    """고른 줄의 화자를 바꾼다 (0이면 새 화자). 바꾼 화자 번호를 돌려준다"""
    if speaker <= 0:
        speaker = max((ln["speaker"] for ln in result["lines"]), default=0) + 1
    for i in idx:
        result["lines"][i].update(speaker=speaker, edited=True)
        result["lines"][i].pop("unsure", None)
    _retext(result)
    return speaker


# ---------- 줄 나누기·합치기 ----------
def map_pos(src: str, dst: str, at: int) -> tuple[int, bool]:
    """src의 at번째 자리가 dst의 몇 번째인지. 그 자리 글이 서로 달라 길이 비율로 어림했으면 둘째 값이 False"""
    if src == dst:
        return at, True
    for tag, a, b, c, d in difflib.SequenceMatcher(None, src, dst, autojunk=False).get_opcodes():
        if tag == "equal" and a <= at <= b and b - a >= 2:
            return c + at - a, True
    return round(at / max(1, len(src)) * len(dst)), False


def _snap(text: str, at: int) -> int:
    """낱말 가운데면 가까운 띄어쓰기로 옮긴다 (원래 글·고치기 전 글을 어림해서 나눌 때)"""
    gaps = [m.start() for m in re.finditer(r"\s", text)]
    return min(gaps, key=lambda g: abs(g - at)) if gaps else at


def _cut(src: str, dst: str, at: int) -> tuple[str, str]:
    k, sure = map_pos(src, dst, at)
    k = k if sure else _snap(dst, k)
    return dst[:k].strip(), dst[k:].strip()


def _share_fix(log: list[dict], left: str, line: int) -> tuple[list[dict], list[dict]]:
    """용어 바꾸기 기록을 나뉜 두 줄에 나눈다. 기록에는 자리가 없어서 앞줄에 그 말이 나오는 횟수만큼 앞줄에 준다"""
    a, b, room = [], [], {}
    for f in log:
        w = f["from"] if f.get("suggest") else f["to"]
        if w not in room:
            room[w] = left.count(w)
        room[w] -= 1
        (a if room[w] >= 0 else b).append({**f, "line": line if room[w] >= 0 else line + 1})
    return a, b


def _shift(result: dict, line: int, by: int) -> tuple[list[dict], dict]:
    """line 뒤의 줄 번호를 by만큼 민 용어 기록과 원래 글 (line 줄의 것은 뺀다)"""
    log = [{**f, "line": f["line"] + by} if (f.get("line") or 0) > line else f
           for f in result.get("glossary_fix") or [] if f.get("line") != line]
    orig = {str(int(k) + by if int(k) > line else int(k)): v for k, v in (result.get("line_original") or {}).items() if int(k) != line}
    return log, orig


def split(result: dict, i: int, at: int) -> bool:
    """줄을 글의 at번째 자리에서 둘로 나눈다. 시각은 낱말 시각으로, 고친 글이라 맞지 않으면 어림해서 정한다.
    낱말 시각으로 나눴으면 True. 외국어 줄의 번역은 어디서 나뉘는지 알 수 없어 비운다 (부르는 쪽이 다시 번역한다)"""
    ln = result["lines"][i]
    text = ln["text"]
    left, right = text[:at].strip(), text[at:].strip()
    if not left or not right:
        raise ValueError("줄의 처음이나 끝에서는 나눌 수 없어요")
    ws = [w for w in suspect._line_words(result)[i]]
    joined = "".join(w["word"] for w in ws)
    sure = False
    if len(ws) >= 2:
        pos, sure = map_pos(text, joined.strip(), at)
        pos += len(joined) - len(joined.lstrip())
        ends, n = [], 0
        for w in ws[:-1]:
            n += len(w["word"])
            ends.append(n)
        k = min(range(len(ends)), key=lambda j: abs(ends[j] - pos)) + 1
        end, start = ws[k - 1]["end"], ws[k]["start"]
    else:
        end = start = ln["start"] + (ln["end"] - ln["start"]) * at / len(text)
    a = {**ln, "end": round(end, 3), "text": left}
    b = {**ln, "start": round(start, 3), "text": right}

    log, orig = _shift(result, i, 1)
    fa, fb = _share_fix([f for f in result.get("glossary_fix") or [] if f.get("line") == i], left, i)
    base = (result.get("line_original") or {}).get(str(i))
    if base is not None:
        oa, ob = _cut(text, base, at)
        orig.update({str(i + j): o for j, (o, f) in enumerate(((oa, fa), (ob, fb))) if o and f})
    be = ln.get("before_edit")
    if be:
        ta, tb = _cut(text, be["text"], at)
        xa, xb = _share_fix(be["fix"], ta, i)
        oa, ob = _cut(be["text"], be["original"], len(ta)) if be.get("original") else (None, None)
        for part, t, fx, o in ((a, ta, xa, oa), (b, tb, xb, ob)):
            part.pop("before_edit")
            if t and t != part["text"]:  # 그 조각은 고친 적이 없으면 "직접 고침"이 아니다
                part["before_edit"] = {"text": t, "tr": None, "fix": fx, "original": o or None}
            elif t:
                log += fx
                if o and fx:
                    orig[str(i if part is a else i + 1)] = o
    if "tr" in ln:
        a["tr"] = b["tr"] = ""
    result["lines"][i:i + 1] = [a, b]
    result["glossary_fix"], result["line_original"] = _by_line(log + fa + fb), orig
    _retext(result)
    return sure


def merge(result: dict, i: int) -> None:
    """i번째 줄에 바로 다음 줄을 합친다. 화자가 다르면 윗줄 화자가 된다"""
    a, b = result["lines"][i], result["lines"][i + 1]
    if a.get("lang") != b.get("lang"):
        raise ValueError("다른 언어로 말한 줄끼리는 합칠 수 없어요")
    old_log, old_orig = result.get("glossary_fix") or [], result.get("line_original") or {}
    fixes = [[{**f, "line": i} for f in old_log if f.get("line") == i + j] for j in (0, 1)]
    origs = [old_orig.get(str(i + j)) for j in (0, 1)]
    join = lambda x, y: " ".join(t for t in (x, y) if t)
    log = [{**f, "line": f["line"] - 1} if (f.get("line") or 0) > i + 1 else f for f in old_log if f.get("line") not in (i, i + 1)]
    orig = {str(int(k) - 1 if int(k) > i + 1 else int(k)): v for k, v in old_orig.items() if int(k) not in (i, i + 1)}
    # 원래 글을 모르는 줄(예전 기록)에 바꾼 용어가 있으면 합친 줄도 원래 글을 모르는 것으로 둔다
    unknown = any(o is None and any(not f.get("suggest") for f in fx) for o, fx in zip(origs, fixes))
    full = None if unknown or origs == [None, None] else join(*(o if o is not None else x["text"] for o, x in zip(origs, (a, b))))
    out = {**a, "end": max(a["end"], b["end"]), "text": join(a["text"], b["text"])}
    if "tr" in a or "tr" in b:
        out["tr"] = join(a.get("tr"), b.get("tr")) if a.get("tr") and b.get("tr") else ""
    if a.get("edited") or b.get("edited") or a["speaker"] != b["speaker"]:
        out["edited"] = True
        out.pop("unsure", None)
    out.pop("before_edit", None)
    if a.get("before_edit") or b.get("before_edit"):
        be = [x.get("before_edit") or {"text": x["text"], "tr": x.get("tr"), "fix": f, "original": o} for x, f, o in zip((a, b), fixes, origs)]
        o2 = None if all(x.get("original") is None for x in be) else join(*(x.get("original") or x["text"] for x in be))
        out["before_edit"] = {"text": join(be[0]["text"], be[1]["text"]), "original": o2,
                              "tr": join(be[0].get("tr"), be[1].get("tr")) or None, "fix": be[0]["fix"] + be[1]["fix"]}
    if full is not None:
        orig[str(i)] = full
    result["lines"][i:i + 2] = [out]
    result["glossary_fix"], result["line_original"] = _by_line(log + fixes[0] + fixes[1]), orig
    _retext(result)


# ---------- 줄 지우기 ----------
def remove(result: dict, idx: list[int]) -> list[list]:
    """고른 줄의 글과 낱말을 뺀다. 그 시간은 남은 줄 가운데 바로 앞 줄에 (앞이 없으면 뒤 줄에) 이어 붙인다.
    지운 구간은 result["removed"]에 남긴다 (화자 수를 다시 맞출 때와 "글자가 없는 곳"을 찾을 때 쓴다). 되돌릴 때 쓸 [[자리, 낱말], ...]을 돌려준다"""
    gone, lines = set(idx), result["lines"]
    if len(gone) >= len(lines):
        raise ValueError("마지막 남은 대화까지 모두 지울 수는 없어요")
    words = result.get("words") or []
    drop = {id(w) for i, ws in enumerate(suspect._line_words(result)) if i in gone for w in ws}
    back = [[k, w] for k, w in enumerate(words) if id(w) in drop]
    if back:
        result["words"] = [w for w in words if id(w) not in drop]
    spans = [[lines[i]["start"], lines[i]["end"]] for i in sorted(gone)]
    new = {old: k for k, old in enumerate(i for i in range(len(lines)) if i not in gone)}
    result["lines"] = [ln for i, ln in enumerate(lines) if i not in gone]
    result["removed"] = sorted((result.get("removed") or []) + spans)
    for i, (a, b) in zip(sorted(gone), spans):
        _absorb(result["lines"], sum(k < i for k in new) - 1, a, b)
    result["glossary_fix"] = [f if f.get("line") is None else {**f, "line": new[f["line"]]}
                              for f in result.get("glossary_fix") or [] if f.get("line") is None or f["line"] in new]
    result["line_original"] = {str(new[int(k)]): v for k, v in (result.get("line_original") or {}).items() if int(k) in new}
    _retext(result)
    return back


def _absorb(lines: list[dict], prev: int, a: float, b: float) -> None:
    ln = lines[max(prev, 0)]
    if prev >= 0:
        ln["end"] = max(ln["end"], b)
    else:
        ln["start"] = min(ln["start"], a)


def absorb_removed(result: dict) -> None:
    """줄을 낱말로 다시 만든 뒤: 지운 구간의 시간을 다시 앞 줄에 이어 붙인다 (낱말은 이미 없어서 글은 되살아나지 않는다)"""
    lines = result.get("lines") or []
    for a, b in (result.get("removed") or []) if lines else []:
        _absorb(lines, max((k for k, ln in enumerate(lines) if ln["start"] <= a), default=-1), a, b)


# ---------- 화자 정리 칸 ----------
def _chunks(ws: list[dict], by_voice: bool = False) -> list[list[dict]]:
    """줄의 낱말을 쉼과 문장 끝에서 잘라 들어 보기 좋은 길이로 나눈다. by_voice: 자동으로 나뉜 목소리 묶음이 바뀌는 곳에서도 자른다"""
    out: list[list[dict]] = []
    for w in ws:
        cur = out[-1] if out else None
        if by_voice and cur and w.get("voice") != cur[-1].get("voice"):
            cur = None
        if cur and not w["word"].startswith(" "):  # 띄어쓰기 없이 이어지는 조각("잡" + "았어요")은 떼지 않는다
            cur.append(w)
        elif cur and w["start"] - cur[-1]["end"] <= 0.8 and w["end"] - cur[0]["start"] <= SAMPLE_MAX \
                and not (cur[-1]["word"].rstrip()[-1:] in ".?!。？！" and cur[-1]["end"] - cur[0]["start"] >= 4):
            cur.append(w)
        else:
            out.append([w])
    return out


def scored(result: dict, by_voice: bool = False):
    """들어 보기 좋은 구간마다 ((점수, 시작, 끝, 줄, 줄 안의 글 자리 둘), 낱말들, 다른 사람 말과 붙어 있나)"""
    lines = result.get("lines") or []
    for i, (ln, ws) in enumerate(zip(lines, suspect._line_words(result))):
        before = min((ln["start"] - x["end"] for x in lines[max(0, i - 1):i] if x["speaker"] != ln["speaker"]), default=9)
        after = min((x["start"] - ln["end"] for x in lines[i + 1:i + 2] if x["speaker"] != ln["speaker"]), default=9)
        ws, done = ws or [{"word": ln["text"], "start": ln["start"], "end": min(ln["end"], ln["start"] + SAMPLE_MAX)}], 0
        for g in _chunks(ws, by_voice):
            text, a = "".join(w["word"] for w in g), done
            done += len(text)
            sec, letters = g[-1]["end"] - g[0]["start"], len(re.sub(r"\W", "", text))
            if sec <= 0 or letters < 2 or suspect.garbled(text, bool(ln.get("lang") not in (None, "ko"))):
                continue
            score = min(sec, 8) / 8 + min(letters / sec, 5) / 5
            score += sum(w.get("p", 0.8) for w in g) / len(g)          # 또렷하게 들린 정도
            near = (g[0] is ws[0] and before < EDGE) + (g[-1] is ws[-1] and after < EDGE)
            score -= 0.6 * near
            score -= 1.5 * (sec < SAMPLE_MIN)
            yield (score, g[0]["start"], g[-1]["end"], i, a, done), g, bool(near)


def overview(result: dict, names: dict) -> list[dict]:
    """화자마다 말한 시간, 줄 수, 대표 발언(길고 또렷하고 다른 사람 말과 떨어진 곳)"""
    lines, by_line = result.get("lines") or [], suspect._line_words(result)
    people: dict[int, dict] = {}
    for ln, ws in zip(lines, by_line):
        p = people.setdefault(ln["speaker"], {"sec": 0.0, "lines": 0, "cands": []})
        p["sec"] += sum(w["end"] - w["start"] for w in ws) if ws else ln["end"] - ln["start"]
        p["lines"] += 1
    for c, _, _ in scored(result):
        people[lines[c[3]]["speaker"]]["cands"].append(c)
    out, length = [], lines[-1]["end"] if lines else 0
    for n, p in sorted(people.items()):
        picked: list[tuple] = []
        for far in (length / 10, 0):  # 되도록 서로 떨어진 때에서 고른다
            for c in sorted(p["cands"], reverse=True):
                if len(picked) < SAMPLES and c not in picked and all(abs(c[1] - x[1]) > far for x in picked) \
                        and (c[2] - c[1] >= SAMPLE_MIN or not picked):
                    picked.append(c)
        out.append({"speaker": n, "name": names.get(str(n)), "sec": round(p["sec"], 1), "lines": p["lines"],
                    "samples": [_sample(lines[c[3]], by_line[c[3]] or [{"word": lines[c[3]]["text"]}], c) for c in sorted(picked, key=lambda c: c[1])]})
    return out


def _sample(ln: dict, ws: list[dict], c: tuple) -> dict:
    """대표 발언의 글은 지금 줄 글(고친 글)에서 그 자리를 찾아 보여 준다"""
    joined = "".join(w["word"] for w in ws)
    pad = len(joined) - len(joined.lstrip())
    a, b = (map_pos(joined.strip(), ln["text"], max(0, min(len(joined.strip()), x - pad)))[0] for x in (c[4], c[5]))
    while 0 < a < len(ln["text"]) and not ln["text"][a - 1].isspace():  # 고친 글과 어긋나도 낱말 가운데서 자르지 않는다
        a -= 1
    while 0 < b < len(ln["text"]) and not ln["text"][b].isspace() and not ln["text"][b - 1].isspace():
        b += 1
    return {"line": c[3], "start": round(c[1], 2), "end": round(c[2], 2), "text": ln["text"][a:b].strip() or joined[c[4]:c[5]].strip()}


_WHO = re.compile(r"(?:참석자?|참가자?|참여자?|화자|출석)\s*(?:명단)?\s*(?:[:：=]|은|는)\s*(.+)")


def attendees(note: str) -> list[str]:
    """내용 칸의 "참석자: 김철수, 박영희(개발)" 줄에서 이름을 뽑는다"""
    out = []
    for row in (note or "").splitlines():
        m = _WHO.search(row)
        for x in re.split(r"[,、/·;&]|\s및\s|\s그리고\s", re.sub(r"\([^)]*\)", "", m[1])) if m else []:
            x = " ".join(x.split()).strip(" .-\"'")
            if 2 <= len(x) <= 15 and not re.search(r"[\[\]]|\d+\s*명", x):
                out.append(x)
    return list(dict.fromkeys(out))
