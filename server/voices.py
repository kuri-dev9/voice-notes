"""기억한 목소리: 사용자가 이름을 붙인 화자의 목소리 지문을 회의마다 따로 들고 있다가, 다른 회의의 이름 창에서 "○○ 님 같아요"라고 추천한다.

- 지문은 정밀 처리가 이미 남긴 목소리 묶음의 평균(CAM++ 192차원)으로 만든다. 소리를 다시 듣거나 모델을 돌리지 않는다.
- 따로 배우고 잊는 절차가 없다: 볼 때마다 지금 이름표와 줄에 맞춰 바뀐 회의만 다시 만든다(sync). 이름을 바꾸거나 되돌리거나, 줄을 옮기거나,
  회의를 휴지통에 넣으면 잘못 배운 것도 그대로 빠진다.
- data/voices.json(권한 600)에만 있다. 화면에는 이름·날짜·닮은 정도만 주고 지문은 주지 않으며, 요약·번역에 넣는 글에도 들어가지 않는다.
- 이름은 절대 저절로 붙이거나 바꾸지 않는다. 애매하면 추천하지 않는다.
{"off": 기억하기를 껐나, "block": [기억하지 않을 이름], "skip": [모두 지우기를 누를 때 배웠던 회의], "meetings": {회의: {"key", "at", "people": {이름: 지문}}}}
"""
import json
import os
import threading
from pathlib import Path

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from server import suspect

PURE = 0.8        # 묶음의 말 가운데 이만큼이 그 화자의 줄일 때만 그 사람 목소리로 본다 (줄을 많이 옮긴 섞인 묶음은 뺀다)
MIN_WINS = 20     # 목소리 창(1초 간격)이 이보다 적으면 지문을 만들지 않는다
# 실제 회의 3개에서 같은 사람 0.91~0.94(한 명은 0.74), 같은 회의실의 다른 사람은 최대 0.86이었다
SURE, GAP = 0.88, 0.08    # 이만큼 닮고 둘째로 닮은 사람과 이만큼 차이가 나야 추천한다
FAR_SURE, FAR_GAP = 0.70, 0.30  # 회의실이 달라 덜 닮게 나와도, 견줄 사람이 셋 이상이고 나머지와 뚜렷이 다르면 추천한다
WARN_GAP = 0.20   # 붙인 이름의 다른 회의 목소리보다 남의 목소리와 이만큼 더 닮았으면 알린다


def prints(result: dict) -> dict[int, np.ndarray]:
    """화자 번호마다 지문. 섞인 묶음뿐이거나 말이 짧은 화자는 없다"""
    vs, lines = result.get("voices") or [], result.get("lines") or []
    if not vs or not lines:
        return {}
    said: list[dict[int, float]] = [{} for _ in vs]
    for ln, ws in zip(lines, suspect._line_words(result)):
        for w in ws:
            if 0 <= w.get("voice", -1) < len(vs):
                d = said[w["voice"]]
                d[ln["speaker"]] = d.get(ln["speaker"], 0.0) + max(0.0, w["end"] - w["start"])
    sums, wins = {}, {}
    for v, d in zip(vs, said):
        n = max(d, key=d.get, default=None)
        if n is None or d[n] < PURE * sum(d.values()) or not sum(d.values()):
            continue
        sums[n] = sums.get(n, 0) + np.asarray(v["mean"], dtype=np.float64) * v["count"]
        wins[n] = wins.get(n, 0) + v["count"]
    return {n: s / np.linalg.norm(s) for n, s in sums.items() if wins[n] >= MIN_WINS and np.linalg.norm(s) > 0}


def compare(mine: dict[int, np.ndarray], names: dict[str, str], book: dict[str, list[tuple[str, np.ndarray]]]) -> dict[str, dict]:
    """화자마다 {"tip": 추천} 또는 {"warn": 이름 확인}. book: 다른 회의의 {이름: [(날짜, 지문)]}"""
    out, tips = {}, []
    for n, vec in mine.items():
        rank = sorted(((float(vec @ v), who, at) for who, ps in book.items() for at, v in ps), reverse=True)
        best: dict[str, tuple] = {}
        for sim, who, at in rank:
            best.setdefault(who, (sim, who, at))
        top = list(best.values())
        if not top:
            continue
        sim, who, at = top[0]
        name = names.get(str(n))
        if name:
            own = best.get(name)
            if own and who != name and sim >= SURE and sim - own[0] >= WARN_GAP:
                out[str(n)] = {"warn": {"name": who, "at": at, "sim": round(sim, 2), "own": round(own[0], 2)}}
            continue
        gap = sim - (top[1][0] if len(top) > 1 else 0.0)
        if who not in names.values() and ((sim >= SURE and gap >= GAP) or (len(top) > 2 and sim >= FAR_SURE and gap >= FAR_GAP)):
            tips.append((sim, n, {"name": who, "at": at, "sim": round(sim, 2),
                                  "next": {"name": top[1][1], "sim": round(top[1][0], 2)} if len(top) > 1 else None}))
    used = set()
    for _, n, tip in sorted(tips, key=lambda t: -t[0]):  # 한 회의에서 같은 이름은 가장 닮은 화자에게만
        if tip["name"] not in used:
            used.add(tip["name"])
            out[str(n)] = {"tip": tip}
    return out


class Voices:
    def __init__(self, path: Path, transcripts: Path, metas):
        self.path, self.transcripts, self.metas = path, transcripts, metas
        self.lock = threading.RLock()

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return {"off": False, "block": [], "skip": [], "meetings": {}, **d}

    def save(self, d: dict) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        tmp.replace(self.path)

    def sync(self) -> dict:
        """지금 이름표와 줄에 맞춘다. 휴지통에 있거나 없어진 회의, 이름을 지운 회의는 빠진다. 바뀐 회의만 다시 읽는다"""
        with self.lock:
            d, now = self.load(), {}
            for m in self.metas() if not d["off"] else []:
                names, rec = m.get("speaker_names") or {}, m["id"]
                path = self.transcripts / f"{rec}.json"
                if m.get("deleted_at") or not names or rec in d["skip"]:
                    continue
                try:
                    key = f"{path.stat().st_mtime_ns}|{json.dumps(names, ensure_ascii=False, sort_keys=True)}"
                    old = d["meetings"].get(rec)
                    if not old or old["key"] != key:
                        got = prints(json.loads(path.read_text(encoding="utf-8")))
                        old = {"key": key, "at": m["created_at"],
                               "people": {names[str(n)]: [round(float(x), 5) for x in v] for n, v in got.items()
                                          if names.get(str(n)) and names[str(n)] not in d["block"]}}
                    now[rec] = old
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            if now != d["meetings"]:
                d["meetings"] = now
                self.save(d)
            return d

    def look(self, rec_id: str, result: dict, names: dict) -> dict[str, dict]:
        """이름 창에 보일 추천과 이름 확인. 이 회의의 지문은 견주는 데 쓰지 않는다"""
        book: dict[str, list] = {}
        for rec, m in self.sync()["meetings"].items():
            for who, v in m["people"].items() if rec != rec_id else ():
                book.setdefault(who, []).append((m["at"], np.asarray(v)))
        return compare(prints(result), names, book) if book else {}

    def drop(self, rec_id: str) -> None:
        """휴지통에 넣거나 완전히 지운 회의의 지문을 바로 지운다"""
        with self.lock:
            d = self.load()
            if d["meetings"].pop(rec_id, None):
                self.save(d)

    def change(self, f) -> None:
        with self.lock:
            d = self.sync()
            f(d)
            self.save(d)

    def view(self) -> dict:
        d, who = self.sync(), {}
        for m in d["meetings"].values():
            for name in m["people"]:
                who.setdefault(name, []).append(m["at"])
        return {"on": not d["off"], "block": d["block"], "people": [{"name": k, "at": sorted(v, reverse=True)} for k, v in sorted(who.items())]}


class Switch(BaseModel):
    on: bool


class Who(BaseModel):
    name: str


def make_router(book: Voices, only_this_mac) -> APIRouter:
    """설정의 "기억한 목소리". 이 노트북의 localhost에서만"""
    api = APIRouter(prefix="/api/voices")

    def guard(request: Request) -> None:
        only_this_mac(request, "기억한 목소리는 이 노트북에서 localhost 주소로 열었을 때만 볼 수 있어요")

    @api.get("")
    def view(request: Request):
        guard(request)
        return book.view()

    @api.put("")
    def switch(body: Switch, request: Request):
        """끄면 지문을 모두 지우고 추천하지 않는다. 다시 켜면 이름을 넣어 둔 회의에서 다시 만든다"""
        guard(request)
        book.change(lambda d: d.update(off=not body.on, meetings=d["meetings"] if body.on else {}))
        return book.view()

    @api.delete("")
    def clear(request: Request):
        """모두 지운다. 지금까지 배운 회의에서는 다시 배우지 않고, 앞으로 이름을 넣는 회의부터 새로 기억한다"""
        guard(request)
        book.change(lambda d: d.update(skip=sorted({*d["skip"], *d["meetings"]}), meetings={}))
        return book.view()

    @api.post("/forget")
    def forget(body: Who, request: Request):
        """한 사람을 지운다. 되살리기 전에는 어느 회의에서도 다시 기억하지 않는다"""
        guard(request)

        def f(d: dict) -> None:
            if not any(body.name in m["people"] for m in d["meetings"].values()):
                raise HTTPException(404, "기억한 목소리에 없는 이름이에요")
            d["block"] = sorted({*d["block"], body.name})
            for m in d["meetings"].values():
                m["people"].pop(body.name, None)
        book.change(f)
        return book.view()

    @api.post("/remember")
    def remember(body: Who, request: Request):
        """지운 사람을 다시 기억한다"""
        guard(request)
        book.change(lambda d: d.update(block=[x for x in d["block"] if x != body.name], meetings={}))
        return book.view()

    return api
