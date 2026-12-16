"""간략·상세 요약의 저장 형식. 화면에서 항목 하나씩 고치고, 글자(md·txt)로 바꿔 복사·내보내기·게시에 쓴다.

summaries/{id}.json:
  {"v": 1, "brief": 칸 | 없음, "detail": 칸 | 없음}
  칸 = {"doc": 문서, "edited": 직접 고쳤나, "first": 처음 만든 문서(고쳤을 때만), "kept": 다시 만들기 전의 고친 문서, "undo": [{label, doc, edited}],
        "asked": 간략을 그대로 두기로 했을 때의 상세 지문}
  문서 = {"title", "lead"(예전 요약의 짧은 요약), "short"(목록 툴팁에 보일 짧은 글), "raw"(예전 요약의 원래 글), "sections": [묶음], "info"(만든 방법·걸린 시간), "sig"(요약한 대화의 지문),
         "spk"(그때의 화자 번호별 시각), "from"(간략: 바탕이 된 상세의 지문)}
  묶음 = {"type": points(핵심) | topic(주제) | decisions(결정) | todos(할 일) | text(그 밖), "name", "items": [항목]}
  항목 = {"text", "label"?(주제: 배경·내용·결론·남은 문제), "lv"?(1이면 하위), "p"?(불릿이 아닌 문단)} | 할 일 {"text", "who", "due"}

summaries/{id}.txt는 간략 요약의 md다. 예전 녹음은 .txt만 있고 글자 그대로 두며, 처음 고칠 때 .json이 생긴다.
"""
import hashlib
import json
import re

KINDS = ("brief", "detail")
NAMES = {"brief": "간략 요약", "detail": "상세 요약"}
TYPES = ("points", "topic", "decisions", "todos", "text")
LABELS = ("배경", "내용", "결론", "남은 문제")
NONE = re.compile(r"^(없음|해당 ?없음|없습니다)\.?$")
UNDO_MAX = 20

_HEAD = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_BULLET = re.compile(r"^(\s*)[-*•]\s+(.*)$")
_LABEL = re.compile(rf"^\**({'|'.join(LABELS)})\**\s*[:：]\**\s*(.*)$")


def todo(text: str) -> dict:
    """"[담당] 할 일 (기한)" 또는 예전 형식 "**담당**: 할 일 (기한)." → {text, who, due}"""
    m = re.match(r"^\[([^\]]{1,40})\]\s*(.+)$", text) or re.match(r"^\*\*([^*]{1,40})\*\*\s*:\s*(.+)$", text)
    who, rest = (m[1].strip(), m[2]) if m else ("", text)
    d = re.match(r"^(.+?)\s*\(([^()]{1,40})\)\.?\s*$", rest)
    return {"text": (d[1] if d else rest).strip(), "who": who, "due": d[2].strip() if d else ""}


def _type(name: str) -> str:
    return "todos" if re.search(r"할 일|액션 아이템", name) else "decisions" if "결정" in name else \
        "points" if "핵심" in name else "text"


def parse(md: str) -> dict:
    """요약 md → 문서. "### 주제"는 주제 묶음이 된다. 모르는 모양이어도 글은 빠뜨리지 않는다"""
    title, secs, cur = "", [], None
    for raw in (md or "").splitlines():
        h = _HEAD.match(raw.strip()) if raw.lstrip().startswith("#") else None
        if h:
            name = re.sub(r"\*\*(.+?)\*\*", r"\1", h[2])
            cur = {"type": "topic" if len(h[1]) >= 3 else _type(name), "name": name, "items": []}
            secs.append(cur)
            continue
        if not raw.strip():
            continue
        if cur is None:
            cur = {"type": "text", "name": "", "items": []}
            secs.append(cur)
        b = _BULLET.match(raw)
        text = (b[2] if b else raw).strip()
        it = {"text": text, **({"lv": 1} if b and len(b[1].expandtabs(4)) >= 2 else {}), **({} if b else {"p": 1})}
        if cur["type"] == "topic":
            m = _LABEL.match(text)
            if m:
                it = {**it, "label": m[1], "text": m[2].strip()}
                cur["open"] = "" if it["text"] else m[1]  # "- 내용:" 아래에 줄을 이어 쓰면 그 줄들이 모두 "내용"이다
            elif cur.get("open"):
                it = {"text": text, "label": cur["open"]}
        if it["text"] and not (cur["type"] == "topic" and NONE.match(it["text"])):
            cur["items"].append(it)
    if secs and secs[0]["name"] == "제목":
        title = " ".join(x["text"] for x in secs.pop(0)["items"])
    elif len(secs) > 1 and secs[0]["name"] and not secs[0]["items"]:  # 모델이 "## 제목" 자리에 제목 글을 바로 쓴 요약
        title = secs.pop(0)["name"]
    secs = [s for s in secs if s["items"] or s["name"] != "주제별 내용"]
    for s in secs:
        s.pop("open", None)
        if len(s["items"]) == 1 and NONE.match(s["items"][0]["text"]) and s["type"] in ("decisions", "todos"):
            s["items"] = []
        elif s["type"] == "todos":
            s["items"] = [x if x.get("lv") or x.get("p") else todo(x["text"]) for x in s["items"]]
    return {"title": title, "lead": "", "sections": secs}


def _item(s: dict, it: dict, bold: bool) -> str:
    if s["type"] == "todos":
        return (f"[{it['who']}] " if it.get("who") else "") + it["text"] + (f" ({it['due']})" if it.get("due") else "")
    lab = it.get("label")
    return (f"**{lab}**: " if bold else f"{lab}: ") * bool(lab) + it["text"]


def to_md(doc: dict, title: str = "", level: int = 2) -> str:
    """문서 → md. level: 묶음 제목의 # 수"""
    h, out = "#" * level, []
    title = title or doc.get("title") or ""
    if title:
        out.append(f"{h} 제목\n{title}")
    if doc.get("lead"):
        out.append(doc["lead"])
    topic = False
    for s in doc["sections"]:
        rows = []
        if s["type"] == "topic" and not topic:
            rows.append(f"{h} 주제별 내용")
            topic = True
        if s["name"]:
            rows.append(f"{h}{'#' if s['type'] == 'topic' else ''} {s['name']}")
        rows += [("" if it.get("p") else "    - " if it.get("lv") else "- ") + _item(s, it, True) for it in s["items"]]
        if not s["items"] and s["type"] in ("decisions", "todos"):
            rows.append("- 없음")
        out.append("\n".join(rows))
    return "\n\n".join(out)


def to_plain(doc: dict, title: str = "") -> str:
    """문서 → 서식 없는 글 (캘린더·메신저·게시용). [제목] / ■ 묶음 / • 항목 / □ 할 일 (담당 / 기한)"""
    clean = lambda t: re.sub(r"`([^`]+)`", r"\1", re.sub(r"\*\*(.+?)\*\*", r"\1", t or "")).strip()
    title, out = title or doc.get("title") or "", []
    if title:
        out.append(f"[{clean(title)}]")
    if doc.get("lead"):
        out.append(clean(doc["lead"]))
    for s in doc["sections"]:
        rows = [f"■ {clean(s['name'])}"] if s["name"] else []
        for it in s["items"]:
            if s["type"] == "todos" and not it.get("lv") and not it.get("p"):
                tail = " / ".join(clean(x) for x in (it.get("who"), it.get("due")) if x)
                rows.append("□ " + (f"{clean(it['text']).rstrip('.')} ({tail})" if tail else clean(it["text"])))
            else:
                rows.append(("" if it.get("p") else "  - " if it.get("lv") else "• ") + clean(_item(s, it, False)))
        if not s["items"] and s["type"] in ("decisions", "todos"):
            rows.append("• 없음")
        out.append("\n".join(rows))
    return "\n\n".join(out)


def short(doc: dict) -> str:
    """목록 툴팁에 보일 짧은 글. 요약을 만들 때 함께 만들고, 직접 고친 요약은 고친 글에서 뽑는다 (지운 말이 툴팁에 남지 않게)"""
    if doc.get("short") is not None:
        return doc["short"]
    items = next((s["items"] for s in doc["sections"] if s["items"] and s["type"] != "todos"), [])
    text = doc.get("lead") or " ".join(re.sub(r"\*\*(.+?)\*\*", r"\1", it["text"]) for it in items[:2])
    return text if len(text) <= 200 else text[:199].rstrip() + "…"


def rev(doc: dict) -> str:
    """내용의 지문 (만든 정보는 빼고)"""
    return hashlib.sha1(json.dumps([doc.get("title"), doc.get("lead"), doc["sections"]], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


def map_text(doc: dict, fn) -> dict:
    """모든 글에 fn을 먹인 새 문서"""
    secs = [{**s, "name": fn(s["name"]), "items": [{k: fn(v) if isinstance(v, str) else v for k, v in it.items()} for it in s["items"]]}
            for s in doc["sections"]]
    return {**doc, "title": fn(doc.get("title") or ""), "lead": fn(doc.get("lead") or ""), "sections": secs}


def renumber(doc: dict, now: dict[str, int]) -> dict:
    """요약을 만들 때의 "화자 N"을 지금 번호로 바꾼다. 지금 누구인지 알 수 없으면 "예전 화자 N"으로 적어 다른 사람으로 읽히지 않게 한다"""
    def one(m):
        n = now.get(m[1])
        return f"화자 {n}" if n else f"예전 화자 {m[1]}"
    return map_text(doc, lambda t: re.sub(r"(?<!예전 )화자 ?(\d+)", one, t))


def clean_doc(d: dict) -> dict:
    """화면에서 보낸 문서를 다듬는다 (모르는 값은 버리고 빈 항목은 뺀다)"""
    line = lambda x, n: " ".join(str(x or "").split())[:n]
    secs = []
    for s in (d.get("sections") or [])[:60]:
        kind = s.get("type") if s.get("type") in TYPES else "text"
        items = []
        for it in (s.get("items") or [])[:300]:
            x = {"text": line(it.get("text"), 3000)}
            if not x["text"]:
                continue
            if kind == "todos" and not it.get("lv") and not it.get("p"):
                x.update(who=line(it.get("who"), 40).strip("[]"), due=line(it.get("due"), 40))
            if it.get("label") in LABELS:
                x["label"] = it["label"]
            x.update({k: 1 for k in ("lv", "p") if it.get(k)})
            items.append(x)
        name = line(s.get("name"), 200)
        if items or kind in ("decisions", "todos"):
            secs.append({"type": kind, "name": name, "items": items})
    return {"title": line(d.get("title"), 200), "lead": line(d.get("lead"), 2000), "sections": secs}
