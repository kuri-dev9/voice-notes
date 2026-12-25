"""등록한 목소리: 사용자가 직접 듣고 "이 사람"이라고 누른 구간만 그 사람의 목소리로 저장해 두고, 회의의 말을 그 목소리들과 견주어 화자를 정한다.

- 화자 이름표에서는 배우지 않는다 (이름을 붙인 묶음에 여러 사람이 섞여 있을 수 있다).
- data/voices.json(권한 600)에만 있다. 목소리 특징은 화면에도 주지 않고 요약·번역에 넣는 글에도 들어가지 않는다.
- 견주기: 1.5초 창(0.5초 간격)마다 사람별 평균과의 코사인을 재고, 앞뒤를 함께 봐서(Viterbi) 정한다.
  값은 bench/scripts/spk_enroll_eval.py에서 쟀다 (합성 대화 5개, 지금 방식 → 등록: 멀리 보통 83.7 → 98.2%, 멀리 빠른 53.5 → 76.6%).
{"people": {이름: [{"id", "rec", "at", "start", "end", "n", "vec"}]}, "skip": {회의: [[시작, 끝], ...]}}
"""
import json
import os
import threading
import uuid
from pathlib import Path

import numpy as np

from server import speakers, suspect

WIN, HOP = 1.5, 0.5               # 견줄 때의 창(초)
CLIP_WIN, CLIP_HOP = 2.0, 1.0     # 등록 구간의 창
PENALTY = 0.2                     # 사람이 바뀔 때의 벌점. 0.5는 빠른 대화에서 더 나빴다
PAUSE, PAUSE_RATE = 0.3, 0.4      # 이만큼 쉰 뒤에는 벌점을 줄인다
GAP = 0.08                        # 1등과 2등의 차이가 이보다 작은 줄은 "확인 필요"
ENROLL_SEC = 20.0                 # 이만큼 모인 사람만 견준다
MIN_PEOPLE = 2                    # 한 명만으로는 남의 말도 그 사람이 된다
# 아래 셋은 재지 못한 어림값이다
UNKNOWN = 0.40                    # 줄에서 가장 닮은 사람과도 이보다 덜 닮았으면 "모르는 목소리"
DIFFERENT = 0.50                  # 같은 사람의 앞 구간과 이보다 덜 닮았으면 다시 묻는다
MIXED = 0.45                      # 한 구간 안의 창이 구간 평균과 이보다 덜 닮았으면 섞인 것으로 보고 들려주지 않는다

CLIP_MIN = 2.5                    # 들려줄 구간의 길이(초). 길어야 10초 (speakers.SAMPLE_MAX)
CLIP_SHORT = 1.2                  # 모자란 사람의 긴 구간이 떨어지면 여기까지 짧은 것도 들려준다
CLIPS, CLIPS_MAX = 48, 500        # 한 번에 들려줄 구간 수, 목소리 특징을 뽑아 둘 구간 수
LITTLE_SEC = 8.0                  # 사용자가 고르면 이만큼만 모인 사람도 견준다 (정확도를 재지 않아 그 사람의 줄은 모두 "확인 필요")
PIECE_PAUSE = 0.5                 # 이만큼 쉰 곳에서 말을 끊어 따로 본다 (같은 사람의 말 사이에 낀 다른 사람의 말이 묻히지 않게)
SHORT = 1.0                       # 이보다 짧은 말은 목소리로 가리기 어렵다 (재지 못함). 앞뒤 사람을 따르고 "확인 필요"로 둔다
SURE_SEC = 1.5                    # 이보다 짧은 줄은 덜 닮아도 "모르는 목소리"로 보내지 않고 "확인 필요"로 둔다


def unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64)
    return v / (np.linalg.norm(v) or 1.0)


def _center(clips: list[dict]) -> np.ndarray:
    return unit(sum(np.asarray(c["vec"]) * c["n"] for c in clips))


def _sec(clips: list[dict]) -> float:
    return sum(c["end"] - c["start"] for c in clips)


# ---------- 들려줄 구간 고르기 ----------
def candidates(result: dict, done: list) -> list[dict]:
    """들려줄 만한 구간 모두. 길고 또렷하고 앞뒤의 다른 사람 말과 떨어진 것부터(자동으로 나뉜 목소리 묶음마다 번갈아, 되도록 서로 떨어진 때에서),
    그다음 짧거나 앞뒤 말과 붙은 것(tight). 무엇을 먼저 들려줄지는 Book.pick이 목소리로 정한다"""
    groups: dict[int, list] = {}
    tight: list = []
    lines, by_line = result.get("lines") or [], suspect._line_words(result)
    for c, g, near in speakers.scored(result, by_voice=True):
        a, b = c[1], c[2]
        if b - a < CLIP_SHORT or any(a < y and x < b for x, y in done):
            continue
        if near or b - a < CLIP_MIN:
            tight.append(c)
        else:
            groups.setdefault(g[0].get("voice", 0), []).append(c)
    queues = []
    for cs in sorted(groups.values(), key=lambda cs: -sum(c[2] - c[1] for c in cs)):
        q: list = []
        for far in (30, 0):
            for c in sorted(cs, reverse=True):
                if c not in q and all(abs(c[1] - x[1]) >= far for x in q):
                    q.append(c)
        queues.append(q)
    long = [q[k] for k in range(max(map(len, queues), default=0)) for q in queues if k < len(q)]
    out = [(c, False) for c in long] + [(c, True) for c in sorted(tight, reverse=True)]
    return [{**speakers._sample(lines[c[3]], by_line[c[3]], c), "tight": t} for c, t in out[:CLIPS_MAX]]


def clip_vectors(clips: list[dict], wins: np.ndarray, embs: np.ndarray) -> list[dict]:
    """구간마다 목소리 특징(vec)과 창 수(n)를 붙인다. 한 구간 안의 목소리가 서로 다르면 뺀다"""
    out = []
    for c in clips:
        mine = embs[(wins[:, 0] >= c["start"] - 0.02) & (wins[:, 1] <= c["end"] + 0.02)]
        if not len(mine):
            continue
        mean = mine.mean(0)
        if (mine @ unit(mean)).min() >= MIXED:
            out.append({**c, "vec": [round(float(x), 5) for x in mean], "n": len(mine)})
    return out


# ---------- 저장 ----------
class Book:
    def __init__(self, path: Path):
        self.path, self.lock = path, threading.RLock()

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            d = {}
        return {"people": {}, "skip": {}, **d}

    def change(self, f):
        """읽고-고치고-쓰기. f(d)의 값을 돌려준다"""
        with self.lock:
            d = self.load()
            out = f(d)
            d["people"] = {k: v for k, v in d["people"].items() if v}
            tmp = self.path.with_suffix(".json.tmp")
            tmp.unlink(missing_ok=True)
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fp:
                json.dump(d, fp, ensure_ascii=False)
            tmp.replace(self.path)
            return out

    def view(self) -> dict:
        """화면에 줄 것 (목소리 특징은 빼고). odd: 그 사람의 다른 구간들과 많이 다른 구간"""
        people = []
        for name, clips in sorted(self.load()["people"].items()):
            rows = []
            for c in clips:
                rest = [x for x in clips if x is not c]
                odd = bool(rest) and float(unit(c["vec"]) @ _center(rest)) < DIFFERENT
                rows.append({k: c[k] for k in ("id", "rec", "at", "start", "end")} | {"odd": odd})
            people.append({"name": name, "sec": round(_sec(clips), 1), "ready": _sec(clips) >= ENROLL_SEC, "clips": rows})
        return {"people": people, "need": ENROLL_SEC, "little": LITTLE_SEC, "min_people": MIN_PEOPLE}

    def ready(self, only: list[str] | None = None, little: list[str] = ()) -> dict[str, np.ndarray]:
        """견줄 사람들의 평균. 두 명이 안 되면 빈 것 (지금 방식으로 나눈다). little: 조금만 모였어도 넣을 사람"""
        got = {n: _center(c) for n, c in self.load()["people"].items()
               if (_sec(c) >= ENROLL_SEC and (not only or n in only)) or (n in little and _sec(c) >= LITTLE_SEC)}
        return got if len(got) >= MIN_PEOPLE else {}

    def doubt(self, name: str, vec) -> str | None:
        """이 구간을 그 사람 것으로 저장하기 전에 다시 물을 까닭"""
        people, v = self.load()["people"], unit(vec)
        sims = {n: float(v @ _center(c)) for n, c in people.items()}
        if name not in sims:
            return None
        other = max((n for n in sims if n != name), key=sims.get, default=None)
        if other and sims[other] - sims[name] >= GAP:
            return f"앞서 등록한 '{name}'보다 '{other}'의 목소리와 더 비슷해요."
        return f"'{name}'(으)로 등록한 앞 구간과 목소리가 많이 달라요." if sims[name] < DIFFERENT else None

    def add(self, rec: str, at: str, clip: dict, name: str) -> str:
        new = {"id": uuid.uuid4().hex[:10], "rec": rec, "at": at, **{k: clip[k] for k in ("start", "end", "n", "vec")}}

        def f(d):
            for who, cs in d["people"].items():  # 같은 구간을 두 사람에게 넣지 않는다
                d["people"][who] = [c for c in cs if not (c["rec"] == rec and c["start"] < new["end"] and new["start"] < c["end"])]
            d["people"].setdefault(name, []).append(new)
        self.change(f)
        return new["id"]

    def done(self, rec: str) -> list:
        """이 회의에서 이미 등록했거나 넘긴 구간"""
        d = self.load()
        return [[c["start"], c["end"]] for cs in d["people"].values() for c in cs if c["rec"] == rec] + (d["skip"].get(rec) or [])

    def pick(self, clips: list[dict], more: str = "") -> tuple[list[dict], dict[str, int]]:
        """(들려줄 순서, 빼 둔 구간 수). 다 모인 사람의 말이 뚜렷한 구간은 빼고, 다 모인 사람들과 덜 닮은 구간부터 들려준다.
        more: 빼 둔 구간 가운데 이 사람의 것을 들려준다"""
        people = self.load()["people"]
        full = [n for n, c in people.items() if _sec(c) >= ENROLL_SEC]
        if not full or not clips:
            return clips[:CLIPS], {}
        names = full + [n for n in people if n not in full]
        sims = np.stack([unit(c["vec"]) for c in clips]) @ np.stack([_center(people[n]) for n in names]).T
        rows: list[tuple] = []
        hidden: dict[str, list] = {}
        for c, s in zip(clips, sims):
            k = int(s.argmax())
            top, second = float(s[k]), float(max(np.delete(s, k), default=-1))
            if k < len(full) and top >= UNKNOWN and top - second >= GAP:
                hidden.setdefault(names[k], []).append((c["tight"], -top, c))
                continue
            alike = float(s[:len(full)].max())
            if alike < UNKNOWN or not c["tight"]:  # 다 모인 사람과 헷갈리는 짧은 말은 들려주지 않는다
                rows.append((alike >= UNKNOWN, c["tight"], alike, c))
        key = lambda r: r[:-1]
        show = sorted(hidden.get(more, []), key=key) if more else sorted(rows, key=key)
        return [r[-1] for r in show][:CLIPS], {n: len(v) for n, v in hidden.items()}


# ---------- 견주어 줄 만들기 ----------
def viterbi(sims: np.ndarray, wins: np.ndarray) -> np.ndarray:
    """창마다 누구인지. 사람이 바뀌면 벌점을 준다"""
    n, k = sims.shape
    best, back = sims[0].copy(), np.zeros((n, k), int)
    for i in range(1, n):
        p = PENALTY * (PAUSE_RATE if wins[i][0] - wins[i - 1][1] >= PAUSE else 1.0)
        t = best[None, :] - p * (1 - np.eye(k))
        back[i] = t.argmax(1)
        best = t.max(1) + sims[i]
    out = [int(best.argmax())]
    for i in range(n - 1, 0, -1):
        out.append(int(back[i][out[-1]]))
    return np.array(out[::-1])


def _nearest(times: np.ndarray, wins: np.ndarray) -> np.ndarray:
    """시각마다 가운데가 가장 가까운 창의 번호"""
    mid = wins.mean(1)
    order = np.argsort(mid, kind="stable")
    m = mid[order]
    i = np.clip(np.searchsorted(m, times), 1, max(1, len(m) - 1))
    if len(m) == 1:
        return np.zeros(len(times), int)
    return order[np.where(times - m[i - 1] <= m[i] - times, i - 1, i)]


def apply(entry: dict, old: dict, new: dict, people: dict[str, np.ndarray], wins: np.ndarray, embs: np.ndarray,
          little: list[str] = ()) -> tuple[dict, dict]:
    """new의 줄을 등록한 목소리로 다시 만든다. (meta에 쓸 값, 센 것)을 돌려준다.
    old is new이면 지금 글 그대로 화자만 다시 정하는 것이고(직접 정한 줄과 직접 고친 글은 줄째로 지킨다),
    아니면 다시 받아쓴 새 결과에 old에서 직접 정한 화자를 시각으로 찾아 입힌다. 용어 고치기(fix_terms) 전에 부른다.
    등록한 누구와도 닮지 않은 말은 목소리로 나뉘어 있던 원래 화자를 지켜 "모르는 목소리 1, 2…"로 둔다.
    little: 조금만 등록한 사람. 그 사람으로 정해진 줄은 모두 "확인 필요"로 둔다"""
    names0, words, who = entry.get("speaker_names") or {}, new.get("words") or [], list(people)
    old_lines = old.get("lines") or []
    sims = embs @ np.stack([people[n] for n in who]).T
    near = _nearest(np.array([(w["start"] + w["end"]) / 2 for w in words]), wins) if words else np.zeros(0, int)
    path = viterbi(sims, wins)

    # 줄째로 지킬 것: keep[낱말 번호] = old의 줄 번호
    keep: dict[int, int] = {}
    bare: list[int] = []   # 낱말이 없는 줄 (글이 사라지지 않게 그대로 둔다)
    at = {id(w): k for k, w in enumerate(words)}
    if old is new:
        for i, (ln, ws) in enumerate(zip(old_lines, suspect._line_words(old))):
            if not ws:
                bare.append(i)
            elif ln.get("edited") or ln.get("before_edit"):
                keep.update({at[id(w)]: i for w in ws})
    else:
        pins = [(i, ln) for i, ln in enumerate(old_lines) if ln.get("edited")]
        for k, w in enumerate(words):
            mid = (w["start"] + w["end"]) / 2
            hit = next((i for s in (0, speakers.PIN_SLACK) for i, ln in pins if ln["start"] - s <= mid <= ln["end"] + s), None)
            if hit is not None:
                keep[k] = hit
    lost = [] if old is new else [ln for i, ln in enumerate(old_lines) if ln.get("edited") and i not in set(keep.values())]

    # 낱말마다 목소리로 나뉘어 있던 원래 화자. 예전에 "모르는 목소리" 하나로 합쳐진 줄은 낱말의 목소리 묶음으로 되찾는다
    origin: list = [None] * len(words)
    for ln, ws in zip(new.get("lines") or [], suspect._line_words(new)):
        for w in ws:
            was = names0.get(str(ln["speaker"])) if old is new else None
            origin[at[id(w)]] = was if speakers.is_unknown(was) and was != speakers.UNKNOWN else \
                ("voice", w["voice"]) if was == speakers.UNKNOWN and "voice" in w else ("line", ln["speaker"])
    # 낯선 사람: 그 화자의 말을 모두 모아 봐도 등록한 누구와도 닮지 않은 원래 화자. 등록한 사람끼리의 회의에는 없어서 결과가 전과 같다
    strange, spoken = set(), {}
    for k, o in enumerate(origin):
        if o is not None and not (k in keep and old_lines[keep[k]].get("edited")):
            spoken.setdefault(o, []).append(k)
    for o, ks in spoken.items():
        if sum(words[k]["end"] - words[k]["start"] for k in ks) >= SURE_SEC and sims[np.unique(near[ks])].mean(0).max() < UNKNOWN:
            strange.add(o)

    def by_hand(ln):  # 직접 정한 줄의 사람. 이름이 없으면 앞 번호로 구별한다
        return names0.get(str(ln["speaker"])) or ("old", ln["speaker"])

    def judge(idx: np.ndarray, sec: float, k: int | None = None):
        """줄의 (사람, 확인 필요면 둘째로 닮은 사람)"""
        m = sims[np.unique(idx)].mean(0)
        k = int(m.argmax()) if k is None else k
        rest = [j for j in range(len(who)) if j != k]
        second = max(rest, key=lambda j: m[j])
        if m.max() < UNKNOWN and sec >= SURE_SEC:
            return speakers.UNKNOWN, None
        return who[k], who[second] if m[k] - m[second] < GAP or m.max() < UNKNOWN or who[k] in little else None

    labs: list = [("keep", keep[k]) if k in keep else int(path[near[k]]) for k in range(len(words))]
    if strange:  # 낯선 사람의 말은 "아무도 아님"까지 넣어 다시 견준다: 등록한 사람과 닮은 곳만 그 사람으로
        path2 = viterbi(np.column_stack([sims, np.full(len(sims), UNKNOWN)]), wins)
        for k, o in enumerate(origin):
            if o in strange and k not in keep:
                labs[k] = int(path2[near[k]]) if path2[near[k]] < len(who) else ("strange", o)
    kept = lambda lab: isinstance(lab, tuple) and lab[0] == "keep"
    runs: list[list] = []
    for k, (w, lab) in enumerate(zip(words, labs)):
        if runs and runs[-1][0] == lab and (kept(lab) or words[runs[-1][1][-1]].get("lang") == w.get("lang")):
            runs[-1][1].append(k)
        else:
            runs.append([lab, [k]])

    cut: list[tuple] = []  # 쉼으로 끊은 조각
    for lab, ks in runs:
        a = 0
        for k in range(1, len(ks) if not kept(lab) else 0):
            if words[ks[k]]["start"] - words[ks[k - 1]]["end"] >= PIECE_PAUSE and words[ks[k - 1]]["end"] - words[ks[a]]["start"] >= SURE_SEC \
                    and words[ks[-1]]["end"] - words[ks[k]]["start"] >= SURE_SEC:
                cut.append((lab, ks[a:k]))
                a = k
        cut.append((lab, ks[a:]))

    out: list[tuple] = []  # (줄, 사람)
    weak: dict[int, str] = {}  # 짧은 말 → 둘째로 닮은 사람
    joint = None           # 바로 앞 조각의 (사람, 둘째, 언어). 같으면 한 줄로 잇는다
    for lab, ks in cut:
        a, b = words[ks[0]]["start"], words[ks[-1]]["end"]
        raw = "".join(words[k]["word"] for k in ks)
        text = raw.strip()
        base = {"start": round(a, 3), "end": round(b, 3), "text": text, **({"lang": words[ks[0]]["lang"]} if words[ks[0]].get("lang") else {})}
        if kept(lab):
            ln = old_lines[lab[1]]
            base = {k: v for k, v in ln.items() if k != "unsure"} if old is new else {**base, "edited": True}
            if ln.get("edited"):
                out.append((base, by_hand(ln)))
                joint = None
                continue
            lab = None
        elif not text:
            continue
        name, maybe = (lab, None) if isinstance(lab, tuple) else judge(near[ks], b - a, lab)
        if not isinstance(lab, tuple) and {origin[k] for k in ks} <= strange and (maybe and name not in little or name == speakers.UNKNOWN):
            name, maybe = ("strange", origin[ks[0]]), None  # 등록한 한 사람과 뚜렷이 닮지 않았으면 원래 화자로
        ln = {**base, **({"unsure": maybe} if maybe else {})}
        short = b - a < SHORT
        if short:
            weak[id(ln)] = who[int(sims[np.unique(near[ks])].mean(0).argsort()[-2])]
        tag = None if lab is None or short else (name, None if name in little else maybe, ln.get("lang"))
        if tag and tag == joint:
            out[-1][0].update(end=ln["end"], text=out[-1][0]["text"] + raw.rstrip())
        else:
            out.append((ln, name))
        joint = tag
    for i in bare:
        ln = old_lines[i]
        idx = _nearest(np.array([(ln["start"] + ln["end"]) / 2]), wins)
        name, maybe = (by_hand(ln), None) if ln.get("edited") else judge(idx, 0.0)
        out.append(({**{k: v for k, v in ln.items() if k != "unsure"}, **({"unsure": maybe} if maybe else {})}, name))
    out.sort(key=lambda x: x[0]["start"])
    firm = [x for x in out if id(x[0]) not in weak]
    for i, (ln, own) in enumerate(out):
        if id(ln) in weak:  # 시각이 가장 가까운 긴 말의 사람을 따른다. 목소리로는 달랐으면 그 사람을 둘째로 적는다
            name = min(firm, key=lambda x: max(x[0]["start"] - ln["end"], ln["start"] - x[0]["end"]), default=(ln, own))[1]
            other = own if isinstance(own, str) and own != name and not speakers.is_unknown(own) else weak[id(ln)]
            ln["unsure"] = other if isinstance(other, str) and other != name else next(n for n in who if n != name)
            out[i] = (ln, name)

    # 모르는 목소리의 이름: 하나뿐이면 번호 없이, 여럿이면 처음 나온 순서대로 (앞서 붙은 번호는 그대로 둔다)
    title = {n: n[1] if isinstance(n, tuple) and n[0] == "strange" and isinstance(n[1], str) else n
             for n in dict.fromkeys(name for _, name in out) if speakers.is_unknown(n) or isinstance(n, tuple) and n[0] == "strange"}
    used = {n for n in title.values() if isinstance(n, str) and n != speakers.UNKNOWN}
    free = (f"{speakers.UNKNOWN} {i}" for i in range(1, len(title) + len(used) + 2) if f"{speakers.UNKNOWN} {i}" not in used)
    title = {n: t if t in used else speakers.UNKNOWN if len(title) == 1 else next(free) for n, t in title.items()}
    out = [(ln, title.get(name, name)) for ln, name in out]

    num: dict = {}
    for ln, name in out:
        ln["speaker"] = num.setdefault(name, len(num) + 1)
    names = {str(n): k for k, n in num.items() if isinstance(k, str)}

    changed, talk = 0, {}  # talk: 사람마다 말한 시간 [지금, 바꾼 뒤]
    if old is new:  # 줄마다 낱말이 가장 많이 온 앞 줄의 이름과 견준다
        where = {id(w): i for i, ws in enumerate(suspect._line_words(old)) for w in ws}
        old_at = [where[id(w)] for w in words]
        starts = [ln["start"] for ln, _ in out]
        seen: list[dict] = [{} for _ in out]
        for k, w in enumerate(words):
            j = max(0, int(np.searchsorted(starts, w["start"] + 0.001, side="right")) - 1)
            sec, was = w["end"] - w["start"], old_lines[old_at[k]]["speaker"]
            seen[j][old_at[k]] = seen[j].get(old_at[k], 0) + sec
            talk.setdefault(names0.get(str(was)) or f"화자 {was}", [0.0, 0.0])[0] += sec
            n = out[j][0]["speaker"]
            talk.setdefault(names.get(str(n)) or f"화자 {n}", [0.0, 0.0])[1] += sec
        for (ln, name), s in zip(out, seen):
            if s and not ln.get("edited"):
                was = old_lines[max(s, key=s.get)]["speaker"]
                changed += name != (names0.get(str(was)) or ("old", was))
    new["lines"] = [ln for ln, _ in out]
    speakers._retext(new)
    anchors = speakers.refresh_anchors(names, {}, new["lines"])
    lost = [{"start": ln["start"], "text": ln["text"][:60]} for ln in lost]
    fields = {"speaker_names": names or None, "speaker_anchors": anchors or None, "names_dropped": None, "pins_lost": lost or None,
              "voice_match": {"people": who}}
    count = {"lines": len(out), "changed": changed, "unsure": sum("unsure" in ln for ln, _ in out),
             "unknown": sum(speakers.is_unknown(name) for _, name in out), "pins": sum(bool(ln.get("edited")) for ln, _ in out),
             "talk": [[n, round(a), round(b)] for n, (a, b) in sorted(talk.items(), key=lambda x: -x[1][1])]}
    return fields, count
