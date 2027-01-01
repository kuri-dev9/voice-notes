import asyncio
import base64
import hashlib
import json
import re
import shutil
import os
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import httpx

from server import glossary as glossary_ai
from server.glossary import Glossary
from server import auth, glossary_fix, power, publish, quality, settings, settings_api, speakers, sumdoc, summary, suspect, voices
from server import translate as tr
from server.pack import unpack
from server.stream import StreamSession, pcm_to_wav
from server.words import WINDOWS, here

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
RECORDINGS_DIR = DATA_DIR / "recordings"
TRANSCRIPTS_DIR = DATA_DIR / "transcripts"
SUMMARIES_DIR = DATA_DIR / "summaries"
# 실시간 번역 녹음(mode=translate)의 번역 결과 {id}.json: 언어 쌍, 줄마다 원문·언어·번역, 번역 지연 통계
TRANSLATIONS_DIR = DATA_DIR / "translations"
META_FILE = DATA_DIR / "meta.json"
# 용어집: 업무 용어(영어 약어 등)를 Whisper 힌트로 넣어 "볼트"→"VoLTE"처럼 바르게 받아쓰게 한다.
# 녹음이 끝날 때마다 이 Mac의 gemma4(Ollama)가 전사본을 읽고 갱신한다 (server/glossary.py). 처음 만들 때 glossary.txt가 있으면 기본값으로 쓴다.
GLOSSARY = Glossary(DATA_DIR / "glossary.json", seed_txt=DATA_DIR / "glossary.txt")

# 올린 녹음·동영상 파일: 원본은 originals/에 보관하고, 워커가 소리만 뽑아 recordings/{id}.wav로 바꾼다
ORIGINALS_DIR = DATA_DIR / "originals"
UPLOADS_DIR = DATA_DIR / "uploads"   # 조각으로 올리는 중인 파일
UPLOAD_MAX = int(os.environ.get("UPLOAD_MAX_MB", "2048")) * 1024 * 1024
UPLOAD_CHUNK = 8 * 1024 * 1024       # 임시 터널은 요청 하나가 100MB를 넘으면 막아서 조각으로 나눠 받는다
UPLOAD_EXTS = {".m4a", ".aac", ".3gp", ".3gpp", ".amr", ".mp3", ".wav", ".flac", ".ogg", ".oga", ".opus", ".webm",
               ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".wma", ".caf", ".aiff", ".aif"}

for d in (RECORDINGS_DIR, TRANSCRIPTS_DIR, SUMMARIES_DIR, ORIGINALS_DIR, UPLOADS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# 전사/화자 분리는 macOS에서 직접 실행하는 추론 워커(worker/app.py)가 맡는다.
# Docker 컨테이너는 Mac GPU에 접근할 수 없기 때문. 컨테이너에서는 host.docker.internal로 호스트에 닿는다.
WORKER_URL = os.environ.get("WORKER_URL", "http://host.docker.internal:8096").rstrip("/")
# 정밀 처리 결과에서 한글로 적힌 영어 용어("틸트", "볼트")를 용어집 표기로 고친다 (server/glossary_fix.py). 기본 꺼짐
GLOSSARY_FIX = os.environ.get("GLOSSARY_FIX", "1").lower() in ("1", "true", "on")


app = FastAPI(title="voice-notes")
app.add_middleware(auth.Gate)  # 이 노트북 말고는 모두 로그인 (server/auth.py)


# ---------- 도는 일과 [중지] ----------
@dataclass
class Job:
    """녹음 하나에 지금 하고 있는 일(글 만들기 또는 요약). 일할 때마다 새로 만든다"""
    stop: threading.Event = field(default_factory=threading.Event)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)  # 워커에 알려 주는 이름 (진행, 중지)
    engs: list[settings.Engine] = field(default_factory=list)  # 요약이면 쓸 모델들 (순위대로)
    eng: settings.Engine | None = None                         # 그중 지금 쓰는 것
    waking: bool = False                                       # 받아쓰기 프로그램이 켜지기를 기다리는 중
    saving: bool = False                                       # 결과를 저장하기 시작했다: 이때부터는 멈추지 않는다
    at: float = field(default_factory=time.monotonic)          # 시작한 때 (화면의 "지난 시간")
    next: "Job | None" = None                                  # 이어서 할 요약
    then: dict | None = None                                   # 글을 다 만든 뒤 이어서 요약할 때 {by: 허락한 순위, over: 직접 고친 요약도 바꾸나, tz}

    def check(self) -> None:
        if self.stop.is_set():
            raise settings.Stopped

    def begin_save(self) -> None:
        """다 만든 결과를 저장하기 직전에 부른다. 중지가 먼저면 Stopped, 아니면 이 뒤의 중지를 받지 않는다 (반쯤 저장되지 않게)"""
        with _job_lock:
            self.check()
            self.saving = True


JOBS: dict[str, Job] = {}
_job_lock = threading.Lock()


def summary_job(engs: list[settings.Engine]) -> Job:
    return Job(engs=engs, eng=engs[0], stop=engs[0].stop)  # [중지]는 순위의 모두가 같이 쓴다


def start_job(rec_id: str, engs: list[settings.Engine] | None = None) -> Job:
    job = JOBS[rec_id] = summary_job(engs) if engs else Job()
    return job


def end_job(rec_id: str, job: Job) -> None:
    with _job_lock:
        if JOBS.get(rec_id) is job:
            JOBS.pop(rec_id)


def call_worker(audio_path: Path, priority: str = "batch", run: Job | None = None, **fields) -> dict:
    """run: 이 일의 Job. 워커가 꺼져 있으면 켜지기를 기다리고, 그동안 [중지]를 받는다"""
    if run:
        run.waking = True
    with power.use(run and run.stop):
        if run:
            run.waking = False
        with audio_path.open("rb") as f:
            res = requests.post(
                f"{WORKER_URL}/transcribe",
                files={"audio": (audio_path.name, f)},
                data={**{k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in fields.items()},
                      "priority": priority},
                timeout=(5, 3600),
            )
    if res.status_code == 409 and "stopped" in res.text:
        raise settings.Stopped
    if res.status_code == 503:
        raise RuntimeError("추론 워커가 아직 모델을 불러오는 중이에요. 잠시 후 다시 시도해주세요.")
    res.raise_for_status()
    return res.json()


@app.on_event("startup")
def mark_interrupted():
    power.watch(lambda: bool(JOBS) or why_busy("worker"))
    # 이전 실행 중 컨테이너가 재시작되면서 끊긴 작업은 영원히 "처리 중"으로 남으므로,
    # 재시작 시 그런 항목을 실패로 표시해 재시도 버튼이 뜨게 한다.
    items = read_meta()
    changed = False
    for item in items:
        if item.pop("lang_check", None):  # 하다 만 외국어 확인은 하지 않은 것으로
            changed = True
        if item.get("status") == "summarizing" and item.get("translating"):
            # 글은 만들었고 외국어 줄을 번역하던 중: 번역 안 된 줄 수만 남긴다 ("요약 만들기" 때 이어서 번역한다)
            item["status"] = "done"
            item.pop("translating", None)
            item.pop("summary_wait", None)
            item["tr_failed"] = untranslated(item["id"]) or None
            changed = True
        elif item.get("status") == "summarizing":
            # 받아쓰기는 끝났고 요약만 중단됨: 결과는 그대로 두고 요약만 다시 만들 수 있게 한다
            item["status"] = "done"
            if not item.pop("voice_step", None):  # 회의 녹음 뒤 목소리 맞추기 중이었으면 실시간 화자 그대로 둔다
                item["summary_error"] = "서버 재시작으로 요약이 중단됐어요. 요약 만들기를 다시 눌러 주세요."
            for k in ("summary_wait", "summary_step", "summary_run"):
                item.pop(k, None)
            changed = True
        elif item.get("status") in ("transcribing", "queued", "converting"):
            item["status"] = "error"
            item["error"] = "서버 재시작으로 처리가 중단됐어요. 다시 시도해주세요."
            changed = True
        elif item.get("status") in ("recording", "finishing"):
            # 실시간 녹음 도중 서버가 재시작됨: 받아둔 오디오까지 wav로 살려서 "녹음됨"으로 둔다 (텍스트는 버튼을 눌러 만든다)
            pcm, wav = RECORDINGS_DIR / f"{item['id']}.pcm", RECORDINGS_DIR / f"{item['id']}.wav"
            if pcm.exists() and pcm.stat().st_size:
                item["duration"] = round(pcm.stat().st_size / 32000, 3)  # 16kHz 16bit
                pcm_to_wav(pcm, wav)
                pcm.unlink()
            if wav.exists():
                item.update(status="recorded", interrupted=True)
                as_plain_recording(item)  # 원문·번역은 메모리에만 있어 사라졌다
            else:
                item.update(status="error", error="녹음 중 서버가 재시작됐고, 저장된 소리가 없어요.")
            changed = True
    if changed:
        write_meta(items)
    # 하루 넘게 마치지 않은 조각 올리기는 지운다
    for d in UPLOADS_DIR.iterdir():
        if d.is_dir() and time.time() - d.stat().st_mtime > 86400:
            shutil.rmtree(d, ignore_errors=True)


def as_plain_recording(entry: dict) -> None:
    """실시간 결과가 없는 번역 녹음을 보통 녹음처럼 받아쓰게 한다"""
    if entry.pop("mode", None) == "translate":
        entry["stt_langs"] = STT_LANGS[2] if "en" in (entry.get("langs") or []) else STT_LANGS[1]


def utc_now(timespec: str = "auto") -> str:
    """저장하는 시각은 UTC에 시간대를 붙여 둔다 (+00:00). 화면·내보내기는 브라우저 현지 시각으로 바꿔 보여 준다.
    예전 기록은 시간대 없이 저장됐지만 컨테이너가 UTC라 UTC로 읽으면 된다 (meta는 다시 쓰지 않는다)"""
    return datetime.now(timezone.utc).isoformat(timespec=timespec)


def parse_utc(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def glossary() -> str:
    return GLOSSARY.prompt()


def fix_terms(result: dict) -> dict:
    if GLOSSARY_FIX:
        glossary_fix.apply(result, GLOSSARY.load()["terms"])
    return result


# 다시 처리에서 고를 수 있는 언어 묶음. 첫째는 언제나 한국어(기본 언어이자 번역해 보여 줄 언어)
STT_LANGS = (["ko"], ["ko", "ja"], ["ko", "ja", "en"])


def parse_stt_langs(langs: str) -> list[str] | None:
    """화면에서 고른 회의 언어(ko | ko,ja | ko,ja,en). 한국어만이면 None (meta.stt_langs는 여러 언어일 때만 남긴다)"""
    picked = langs.split(",") if langs else ["ko"]
    if picked not in STT_LANGS:
        raise HTTPException(400, "받아쓸 언어가 올바르지 않아요")
    return picked if len(picked) > 1 else None


def translate_foreign(result: dict, cache: dict[tuple[str, str], str] | None = None, local_only: bool = False,
                      stop: threading.Event | None = None) -> int:
    """여러 언어로 받아쓴 결과의 외국어 줄에 한국어 번역(tr)을 붙인다. 번역하지 못한 줄 수를 돌려준다.
    stop이 켜지면 하던 문장까지만 하고 나머지는 번역하지 않은 줄로 둔다.
    cache: {(언어, 원문): 번역} 화자 수만 바꿔 줄을 다시 만들 때 앞서 한 번역을 다시 쓴다. local_only면 cache만 쓴다"""
    lines = result.get("lines") or []
    todo = [(i, ln) for i, ln in enumerate(lines) if ln.get("lang") not in (None, "ko") and not ln.get("tr")]
    for _, ln in todo:
        ln["tr"], ln["tr_lang"] = (cache or {}).get((ln["lang"], ln["text"]), ""), "ko"
    todo = [(i, ln) for i, ln in todo if not ln["tr"]]
    if local_only or not todo:
        return len(todo)

    async def run() -> int:
        back, failed = tr.make_backend(WORKER_URL) or tr.OllamaBackend(WORKER_URL), 0
        try:
            for k, (i, ln) in enumerate(todo):
                if stop and stop.is_set():
                    return failed + len(todo) - k
                ctx = [{"speaker": c["speaker"], "text": c["text"][-200:], "tr": c.get("tr")} for c in lines[max(0, i - tr.CONTEXT_LINES):i]]
                # 한 사람이 오래 말한 줄은 문장 몇 개씩 나눠 번역한다 (번역 하나의 출력 길이에 한도가 있다)
                parts = [""]
                for s in re.findall(r".+?(?:[.?!]\s+|[。？！]|$)", ln["text"], re.S):
                    if parts[-1] and len(parts[-1]) + len(s) > (150 if ln["lang"] == "ja" else 400):
                        parts.append("")
                    parts[-1] += s
                try:
                    ln["tr"] = " ".join([(await back.translate(p.strip(), ln["lang"], "ko", ctx, []))[0] for p in parts if p.strip()])
                except Exception as e:
                    print(f"[voice-notes] 외국어 줄 번역 실패: {e}")
                failed += not ln["tr"]
        finally:
            await back.aclose()
        return failed
    return asyncio.run(run())


def untranslated(rec_id: str) -> int:
    """외국어인데 한국어 번역이 비어 있는 줄 수"""
    try:
        lines = json.loads((TRANSCRIPTS_DIR / f"{rec_id}.json").read_text(encoding="utf-8")).get("lines") or []
    except (OSError, ValueError):
        return 0
    return sum(ln.get("lang") not in (None, "ko") and not ln.get("tr") for ln in lines)


def summary_sig(rec_id: str) -> str:
    """요약에 들어가는 글의 지문. 요약을 만든 뒤 대화(글·화자·이름)가 바뀌었는지 알아보는 데 쓴다"""
    return hashlib.sha1(summary_source(rec_id).encode()).hexdigest()[:16]


def keep_summary_sig(rec_id: str) -> None:
    """대화를 바꾸기 직전에 부른다: 지문이 없는 예전 요약이면 바뀌기 전 글의 지문을 남긴다"""
    entry = get_meta(rec_id)
    if entry and not entry.get("summary_sig") and (SUMMARIES_DIR / f"{rec_id}.txt").exists():
        patch_meta(rec_id, summary_sig=summary_sig(rec_id))


def summary_source(rec_id: str) -> str:
    """요약에 넣을 글. 번역이 붙은 줄이 있으면 번역을 함께, 아니면 저장된 글(.txt) 그대로"""
    txt, path = TRANSCRIPTS_DIR / f"{rec_id}.txt", TRANSCRIPTS_DIR / f"{rec_id}.json"
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        if any(ln.get("tr") for ln in result.get("lines") or []):
            return summary_input(result, (get_meta(rec_id) or {}).get("speaker_names"))
    except (OSError, ValueError):
        pass
    return txt.read_text(encoding="utf-8") if txt.exists() else ""


# ---------- 간략·상세 요약 (형식은 server/sumdoc.py) ----------
def read_summaries(rec_id: str) -> dict:
    """{"brief": 칸 | None, "detail": 칸 | None}. 예전 녹음은 .txt(글자 그대로)와 meta의 값으로 간략 요약 칸을 만들어 준다"""
    path, txt = SUMMARIES_DIR / f"{rec_id}.json", SUMMARIES_DIR / f"{rec_id}.txt"
    if path.exists():
        return {k: json.loads(path.read_text(encoding="utf-8")).get(k) for k in sumdoc.KINDS}
    if not txt.exists():
        return dict.fromkeys(sumdoc.KINDS)
    entry = get_meta(rec_id) or {}

    def old(text, lead):
        return {**sumdoc.parse(text), "lead": lead or "", "short": lead or "", "raw": text, "info": entry.get("summary_info"),
                "sig": entry.get("summary_sig"), "spk": entry.get("summary_spk")}
    slot, orig = {"doc": old(txt.read_text(encoding="utf-8"), entry.get("brief"))}, entry.get("summary_orig")
    if orig:
        slot.update(edited=True, first=old(orig["text"], orig.get("brief")))
    return {"brief": slot, "detail": None}


def write_summaries(rec_id: str, slots: dict, **meta) -> None:
    """칸 둘을 저장하고, 간략 요약은 글(.txt)과 목록에 보일 짧은 글·제목(meta)에도 맞춘다"""
    lines = _lines_of(rec_id)
    for slot in filter(None, slots.values()):
        for doc in filter(None, (slot["doc"], slot.get("first"))):  # 예전 요약: 지금까지 대화가 안 바뀌었으면 지금 것이 그때 것이다
            doc["sig"] = doc.get("sig") or summary_sig(rec_id)
            doc["spk"] = doc.get("spk") or speakers.number_spans(lines)
    path = SUMMARIES_DIR / f"{rec_id}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"v": 1, **slots}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    if slots.get("brief"):
        doc = slots["brief"]["doc"]
        (SUMMARIES_DIR / f"{rec_id}.txt").write_text(doc.get("raw") or sumdoc.to_md(doc), encoding="utf-8")
        meta = {"brief": sumdoc.short(doc) or None, "summary_title": doc.get("title") or None, **meta}
    patch_meta(rec_id, summary_orig=None, **meta)


def _lines_of(rec_id: str) -> list[dict]:
    try:
        return json.loads((TRANSCRIPTS_DIR / f"{rec_id}.json").read_text(encoding="utf-8")).get("lines") or []
    except (OSError, ValueError):
        return []


def now_doc(doc: dict, lines: list[dict]) -> dict:
    """요약을 만든 뒤 대화를 바꿔 화자 번호가 달라졌으면 글의 "화자 N"을 지금 번호로 맞춘다"""
    return sumdoc.renumber(doc, speakers.number_map(doc["spk"], lines)) if doc.get("spk") and lines else doc


def named(doc: dict, names: dict) -> dict:
    """"화자 N"을 지금 이름으로"""
    return sumdoc.map_text(doc, lambda t: re.sub(r"(?<!예전 )화자 ?(\d+)", lambda m: names.get(m[1]) or m[0], t))


def view_summaries(rec_id: str, entry: dict, lines: list[dict]) -> dict:
    """화면에 줄 요약 둘. doc의 "화자 N"은 지금 번호(화면이 이름을 입힌다), plain은 이름까지 입힌 복사용 글(제목은 뺀다)"""
    slots, names, sig, out = read_summaries(rec_id), entry.get("speaker_names") or {}, None, {}
    detail = slots["detail"]
    for k, slot in slots.items():
        if not slot:
            continue
        doc, sig = now_doc(slot["doc"], lines), sig or summary_sig(rec_id)
        out[k] = {"doc": {x: doc.get(x) for x in ("title", "lead", "sections")}, "rev": sumdoc.rev(doc), "info": doc.get("info"),
                  "edited": bool(slot.get("edited")), "undo": slot["undo"][-1]["label"] if slot.get("undo") else None,
                  "kept": {"edited": bool(slot["kept"].get("edited"))} if slot.get("kept") else None,
                  "stale": bool(doc.get("sig") and entry.get("status") == "done" and doc["sig"] != sig),
                  "plain": sumdoc.to_plain({**named(doc, names), "title": ""})}
        sent = (entry.get("published") or {}).get(k)
        if sent:
            out[k]["published"] = {x: sent.get(x) for x in ("at", "to", "unknown")} | {
                "changed": sent["sha"] != publish_sha(publish_payload(entry, k, doc))}
    if "brief" in out and detail:
        # 상세를 고쳐서 간략과 달라졌나. 예전 요약(from 없음)은 상세를 직접 고쳤을 때만 묻는다
        cur, was = sumdoc.rev(detail["doc"]), slots["brief"]["doc"].get("from")
        out["brief"]["behind"] = (cur != was if was else bool(detail.get("edited"))) and slots["brief"].get("asked") != cur
    return out


def summary_text(rec_id: str, kind: str, fmt: str = "plain") -> str:
    """간략(brief)이나 상세(detail) 요약을 밖에 내보낼 글로. 복사·내보내기·게시가 같은 글을 쓴다"""
    entry, slot = _must_meta(rec_id), read_summaries(rec_id).get(kind)
    if not slot:
        return ""
    doc = named(now_doc(slot["doc"], _lines_of(rec_id)), entry.get("speaker_names") or {})
    return (sumdoc.to_md if fmt == "md" else sumdoc.to_plain)(doc, entry.get("title") or "")


def speaker_label(n: int, names: dict | None) -> str:
    return (names or {}).get(str(n)) or f"화자 {n}"


def format_transcript(result: dict, names: dict | None = None) -> str:
    # 화자가 2명 이상으로 구분됐거나 이름을 붙였을 때만 [화자 N]/[이름] 라벨을 붙인다.
    # 이름이 들어간 이 글이 요약에도 그대로 들어가서, 요약이 이름으로 적힌다
    lines = result.get("lines") or []
    if lines and (result.get("speakers", 0) >= 2 or names):
        return "\n".join(f"[{speaker_label(ln['speaker'], names)}] {ln['text']}" for ln in lines)
    return result.get("text", "").strip()


# meta.json은 요청 처리와 뒤에서 도는 처리(받아쓰기·요약)가 같이 읽고 쓴다. 읽고-고치고-쓰기를 이 잠금 안에서 한다
_meta_lock = threading.RLock()
# 사용자가 화면에서 바꾸는 값과 요약이 만든 값. 뒤에서 도는 처리는 시작할 때 읽어 둔 entry를 끝에 통째로 쓰는데,
# 그 사이 바꾼 이름·목록·휴지통이 옛 값으로 돌아가지 않게 저장할 때 늘 지금 저장된 값을 유지한다
# (이 값들은 patch_meta로만 바꾼다)
STICKY_FIELDS = ("title", "note", "summary_sig", "list_id", "deleted_at", "brief", "summary_title", "published", "audio_deleted")
# 상태 흐름: recording → finishing(종료를 누른 뒤 저장이 끝날 때까지) → (converting) → recorded(녹음만 저장됨) → queued → transcribing → done(글 있음, 요약은 없을 수 있음)
# → summarizing → done. recorded와 done에서는 사용자가 버튼을 눌러야 다음으로 간다
# 처리 중이라 지울 수 없는 상태
BUSY_STATUSES = {"recording", "finishing", "transcribing", "summarizing", "queued", "converting"}


def read_meta() -> list[dict]:
    if not META_FILE.exists():
        return []
    return json.loads(META_FILE.read_text(encoding="utf-8"))


def write_meta(items: list[dict]) -> None:
    # 쓰는 도중 다른 요청이 읽으면 깨진 JSON을 받을 수 있어서, 임시 파일에 쓰고 원자적으로 바꿔치기한다.
    tmp_path = META_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(META_FILE)


VOICES = voices.Book(DATA_DIR / "voices.json")  # 사용자가 듣고 확인한 목소리 (server/voices.py)


def get_meta(rec_id: str) -> dict | None:
    return next((i for i in read_meta() if i["id"] == rec_id), None)


def upsert_meta(entry: dict, keep_sticky: bool = True) -> None:
    with _meta_lock:
        items = read_meta()
        old = next((i for i in items if i["id"] == entry["id"]), None)
        if old is not None and keep_sticky:
            entry = {k: v for k, v in entry.items() if k not in STICKY_FIELDS}
            entry.update({k: old[k] for k in STICKY_FIELDS if k in old})
        items = [i for i in items if i["id"] != entry["id"]]
        items.append(entry)
        items.sort(key=lambda i: i["created_at"], reverse=True)
        write_meta(items)


def patch_meta(rec_id: str, **fields) -> dict | None:
    """지금 저장된 entry에 fields만 바꿔 쓴다 (값이 None이면 지운다). 이름·목록·휴지통·짧은 요약은 이걸로만 바꾼다"""
    with _meta_lock:
        entry = get_meta(rec_id)
        if entry is None:
            return None
        for k, v in fields.items():
            if v is None:
                entry.pop(k, None)
            else:
                entry[k] = v
        upsert_meta(entry, keep_sticky=False)
        return entry


@app.get("/health")
def health():
    """worker.usable: 꺼져 있어도 필요하면 저절로 켜진다 (거짓일 때만 화면이 꺼졌다고 알린다)"""
    now = power.look()
    on = now["state"] == "on"
    return {"ok": True, "worker": {**((on and power.info("health", "/health", 2)) or {}), "ok": on, "state": now["state"], "usable": power.usable(now)}}


@app.get("/api/glossary")
def get_glossary():
    data = GLOSSARY.load()
    from server.glossary import ranked, score
    return {
        "prompt": GLOSSARY.prompt(),
        # auto_forms: 정밀 처리 뒤 용어 고치기(glossary_fix)가 자동으로 만들어 쓰는 한글 표기. misheard_as는 저장된 표기
        "terms": [{**t, "score": round(score(t), 2), "auto_forms": glossary_fix.auto_forms(t["term"])} for t in ranked(data["terms"])],
        "fix_enabled": GLOSSARY_FIX,
        # 예전에 Claude 키가 없어 건너뛴 기록은 지금 설정과 상관없어 보이지 않는다 (파일에는 남아 있다)
        "history": [h for h in data["history"] if "ANTHROPIC_API_KEY" not in (h.get("note") or "")][-10:][::-1],
        "ai_enabled": glossary_ai.enabled(),
        "ai_model": settings.local_engine().model,
    }


@app.post("/api/glossary/terms")
def add_glossary_term(term: str = Form(...)):
    try:
        GLOSSARY.add_manual(term)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return get_glossary()


@app.post("/api/glossary/terms/{term}/misheard")
def add_misheard(term: str, text: str = Form(...)):
    """이 표기를 term으로 바꾸게 한다. 이미 끝난 녹음에는 "다시 처리"로 적용된다"""
    try:
        GLOSSARY.add_misheard(term, text)
    except KeyError:
        raise HTTPException(404, "용어집에 없는 용어예요")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return get_glossary()


@app.delete("/api/glossary/terms/{term}/misheard/{text}")
def remove_misheard(term: str, text: str):
    try:
        GLOSSARY.remove_misheard(term, text)
    except KeyError:
        raise HTTPException(404, "용어집에 없는 용어예요")
    return get_glossary()


@app.delete("/api/glossary/terms/{term}/keep/{form}")
def remove_keep_form(term: str, form: str):
    """"바꾸지 않는 표기"에서 빼서 다시 자동으로 바꾸게 한다"""
    try:
        GLOSSARY.set_keep(term, form, False)
    except KeyError:
        raise HTTPException(404, "용어집에 없는 용어예요")
    return get_glossary()


@app.delete("/api/glossary/terms/{term}")
def remove_glossary_term(term: str):
    GLOSSARY.remove(term)
    return get_glossary()


@app.post("/api/recordings/{rec_id}/glossary")
def refresh_glossary_from(rec_id: str, background_tasks: BackgroundTasks):
    """이미 처리된 녹음으로 용어집 AI 갱신을 다시 돌린다."""
    txt = TRANSCRIPTS_DIR / f"{rec_id}.txt"
    if get_meta(rec_id) is None or not txt.exists():
        raise HTTPException(404, "전사본이 없어요")
    background_tasks.add_task(update_glossary, rec_id, txt.read_text(encoding="utf-8"))
    return {"ok": True}


@app.get("/api/recordings")
def list_recordings():
    """휴지통에 넣은 것(deleted_at)까지 모두 준다. 화면이 목록·휴지통으로 나눠 보여 준다"""
    return [{k: v for k, v in i.items() if k not in ("summary_orig", "summary_sig", "summary_spk", "speaker_anchors", "published", "prev", "before")} | ({"prev": True} if i.get("prev") else {}) for i in read_meta()]


# ---------- 녹음 이름·목록·휴지통 ----------
# 사용자 목록 data/lists.json: [{id, name, created_at}]. 녹음은 meta.list_id로 목록 하나에만 들어간다
LISTS_FILE = DATA_DIR / "lists.json"
TITLE_MAX = 80
NOTE_MAX = 2000  # 사용자가 적는 회의 내용(참석자, 안건, 용어)


def read_lists() -> list[dict]:
    return json.loads(LISTS_FILE.read_text(encoding="utf-8")) if LISTS_FILE.exists() else []


def write_lists(lists: list[dict]) -> None:
    tmp = LISTS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(lists, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(LISTS_FILE)


def _clean_name(name: str, limit: int) -> str:
    return " ".join(name.split())[:limit]


def _must_meta(rec_id: str) -> dict:
    entry = get_meta(rec_id)
    if entry is None:
        raise HTTPException(404, "녹음이 없어요")
    return entry


def _busy(entry: dict) -> bool:
    return entry.get("status") in BUSY_STATUSES or entry["id"] in SESSIONS


@app.post("/api/recordings/{rec_id}/title")
def set_title(rec_id: str, title: str = Form("")):
    """녹음 이름 (빈 이름이면 지워서 날짜로 보인다). 처리 중에도 바꿀 수 있다"""
    _must_meta(rec_id)
    return patch_meta(rec_id, title=_clean_name(title, TITLE_MAX) or None)


class NoteEdit(BaseModel):
    title: str | None = None  # None이면 그대로 둔다
    note: str | None = None


def note_fields(title: str | None, note: str | None) -> dict:
    out = {}
    if title is not None:
        out["title"] = _clean_name(title, TITLE_MAX) or None
    if note is not None:
        out["note"] = note.replace("\r\n", "\n").replace("\x00", "").strip()[:NOTE_MAX] or None
    return out


@app.put("/api/recordings/{rec_id}/note")
def set_note(rec_id: str, body: NoteEdit):
    """제목(주제)과 간단한 내용. 녹음 중·처리 중에도 바꿀 수 있고, 다음에 텍스트나 요약을 만들 때 쓴다"""
    _must_meta(rec_id)
    entry = patch_meta(rec_id, **note_fields(body.title, body.note))
    return {"id": rec_id, "title": entry.get("title"), "note": entry.get("note")}


@app.post("/api/recordings/{rec_id}/list")
def set_list(rec_id: str, list_id: str = Form("")):
    """녹음을 목록으로 옮긴다 (빈 값이면 목록에서 뺀다)"""
    _must_meta(rec_id)
    if list_id and not any(x["id"] == list_id for x in read_lists()):
        raise HTTPException(404, "목록이 없어요")
    return patch_meta(rec_id, list_id=list_id or None)


@app.post("/api/recordings/{rec_id}/trash")
def trash_recording(rec_id: str):
    """휴지통으로 보낸다 (파일은 그대로). 녹음·처리 중인 것은 막는다"""
    entry = _must_meta(rec_id)
    if _busy(entry):
        raise HTTPException(409, "녹음하거나 처리하는 중이라 지울 수 없어요. 끝난 뒤에 지워 주세요.")
    return patch_meta(rec_id, deleted_at=utc_now("seconds"))


@app.post("/api/recordings/{rec_id}/untrash")
def untrash_recording(rec_id: str):
    _must_meta(rec_id)
    return patch_meta(rec_id, deleted_at=None)


@app.delete("/api/recordings/{rec_id}")
def delete_recording(rec_id: str):
    """완전 삭제: 휴지통에 있는 녹음만, 녹음·받아쓴 글·요약·번역 파일까지 지운다 (되돌릴 수 없음)"""
    entry = _must_meta(rec_id)
    if not entry.get("deleted_at"):
        raise HTTPException(409, "휴지통에 넣은 녹음만 완전히 지울 수 있어요")
    if _busy(entry):
        raise HTTPException(409, "처리하는 중이라 지울 수 없어요")
    if not re.fullmatch(r"[0-9A-Za-z_]+", rec_id):
        raise HTTPException(400, "bad id")
    removed = 0
    for d in (RECORDINGS_DIR, ORIGINALS_DIR, TRANSCRIPTS_DIR, SUMMARIES_DIR, TRANSLATIONS_DIR):
        for f in d.glob(f"{rec_id}.*"):
            f.unlink(missing_ok=True)
            removed += 1
    with _meta_lock:
        write_meta([i for i in read_meta() if i["id"] != rec_id])
    return {"id": rec_id, "removed_files": removed}


@app.get("/api/lists")
def get_lists():
    return read_lists()


@app.post("/api/lists")
def create_list(name: str = Form(...)):
    name = _clean_name(name, 40)
    if not name:
        raise HTTPException(400, "목록 이름을 적어 주세요")
    with _meta_lock:
        lists = read_lists()
        if any(x["name"] == name for x in lists):
            raise HTTPException(409, f"'{name}' 목록이 이미 있어요")
        lists.append({"id": uuid.uuid4().hex[:8], "name": name, "created_at": utc_now("seconds")})
        write_lists(lists)
    return lists


@app.post("/api/lists/{list_id}")
def rename_list(list_id: str, name: str = Form(...)):
    name = _clean_name(name, 40)
    if not name:
        raise HTTPException(400, "목록 이름을 적어 주세요")
    with _meta_lock:
        lists = read_lists()
        item = next((x for x in lists if x["id"] == list_id), None)
        if item is None:
            raise HTTPException(404, "목록이 없어요")
        if any(x["name"] == name and x["id"] != list_id for x in lists):
            raise HTTPException(409, f"'{name}' 목록이 이미 있어요")
        item["name"] = name
        write_lists(lists)
    return lists


@app.delete("/api/lists/{list_id}")
def delete_list(list_id: str):
    """목록만 지운다. 안의 녹음은 "목록 없음"으로 간다"""
    with _meta_lock:
        lists = read_lists()
        if not any(x["id"] == list_id for x in lists):
            raise HTTPException(404, "목록이 없어요")
        write_lists([x for x in lists if x["id"] != list_id])
        items = read_meta()
        for i in items:
            if i.get("list_id") == list_id:
                i.pop("list_id")
        write_meta(items)
    return read_lists()


@app.get("/api/recordings/{rec_id}")
def get_recording(rec_id: str):
    entry = get_meta(rec_id)
    if entry is None:
        raise HTTPException(404, "not found")
    txt_path = TRANSCRIPTS_DIR / f"{rec_id}.txt"
    summary_path = SUMMARIES_DIR / f"{rec_id}.txt"
    entry = dict(entry)
    entry["transcript"] = txt_path.read_text(encoding="utf-8") if txt_path.exists() else None
    entry["summary"] = summary_path.read_text(encoding="utf-8") if summary_path.exists() else None
    entry["summaries"] = view_summaries(rec_id, entry, _lines_of(rec_id))
    # 요약을 만든 뒤 대화가 바뀌었나 (화면이 "요약을 다시 만들까요?"라고 알린다)
    entry["summary_stale"] = any(x["stale"] for x in entry["summaries"].values())
    # 정밀 처리 전 실시간으로 나온 글
    entry["draft"] = bool(entry["transcript"] and not (TRANSCRIPTS_DIR / f"{rec_id}.json").exists())
    # 이번 녹음에서 용어 고치기가 바꾼 곳 (원래 표기 → 용어집 표기). 결과 화면에 "고친 용어 N곳"으로 보여 준다
    json_path = TRANSCRIPTS_DIR / f"{rec_id}.json"
    if json_path.exists():  # 처리 중에도 앞서 만든 줄을 준다 (화면이 같은 색과 시각으로 그린다)
        try:
            res = json.loads(json_path.read_text(encoding="utf-8"))
            entry["glossary_fix"] = res.get("glossary_fix")
            # 줄 단위 화면(이름 붙이기·줄 화자 바꾸기)용. 글자와 시각만 보낸다
            entry["lines"] = [{"speaker": ln["speaker"], "start": ln["start"], "end": ln["end"], "text": ln["text"],
                               **({"edited": True} if ln.get("edited") else {}),
                               **({"unsure": ln["unsure"]} if ln.get("unsure") else {}),  # 둘째로 닮은 사람 ("확인 필요")
                               **({"orig": ln["before_edit"]["text"]} if ln.get("before_edit") else {}),
                               **({"lang": ln.get("lang"), "tr": ln.get("tr")} if "tr" in ln else {})}
                              for ln in res.get("lines") or []]
            entry["lines_rev"] = speakers.rev(res.get("lines") or [])
            entry["removed"] = len(res.get("removed") or [])  # 지운 대화 수
            entry["pins"] = sum(bool(ln.get("edited")) for ln in res.get("lines") or [])
        except ValueError:
            pass
    job = JOBS.get(rec_id)
    entry["stopping"] = bool(job and job.stop.is_set() and entry.get("status") in BUSY_STATUSES)
    for k in ("speaker_anchors", "summary_spk", "summary_sig", "summary_orig", "published", "before"):  # 안에서만 쓰는 값
        entry.pop(k, None)
    entry["waking"] = bool(job and job.waking and not entry["stopping"])
    if job and entry.get("status") in BUSY_STATUSES:
        entry["running_sec"] = round(time.monotonic() - job.at)
    if (entry.get("status") == "transcribing" or entry.get("voice_step")) and job and not job.waking:
        # 정밀 처리 진행 막대용 (워커가 받아쓴 초 / 받아쓸 초). 워커가 모르면 없음
        p = worker_progress(job)
        if p:
            entry["progress"] = p
    return entry


def worker_progress(job: Job) -> dict | None:
    try:
        r = requests.get(f"{WORKER_URL}/progress/{job.id}", timeout=0.5)
        return r.json() if r.ok else None
    except requests.RequestException:
        return None


def worker_stop(job: Job) -> None:
    try:
        requests.post(f"{WORKER_URL}/stop/{job.id}", headers={"X-Voice-Notes": "1"}, timeout=(3, 10))
    except requests.RequestException:
        pass  # 워커가 꺼졌으면 하던 일도 없다


MAX_ATTEMPTS = 3


def process_recording(rec_id: str, audio_path: Path, job: Job, attempt: int = 1) -> None:
    """녹음을 글로 만든다 (받아쓰기·화자 나누기·외국어 줄 번역). 요약은 사용자가 "요약 만들기"를 누를 때 한다.
    앞서 만든 글은 새 글이 다 만들어졌을 때만 바꾼다. 그 전에 [중지]를 누르면 Stopped를 낸다 (run_text_job이 되돌린다)"""
    job.check()
    job.saving = False
    entry = dict(get_meta(rec_id) or {"id": rec_id, "created_at": utc_now()})
    entry.update(status="transcribing", attempts=attempt)
    for k in ("error", "lang_check", "lang_hint", "interrupted"):
        entry.pop(k, None)
    upsert_meta(entry)
    try:
        started = time.perf_counter()
        langs = entry.get("stt_langs") or ["ko"]  # 다시 처리에서 고른 언어. 재시도 때도 그대로
        result = call_worker(audio_path, run=job, language="multi" if len(langs) > 1 else "ko", diarize=True, initial_prompt=glossary(),
                             context=hint_context(entry),
                             num_speakers=entry.get("num_speakers") or 0, job=job.id,
                             **({"languages": ",".join(langs)} if len(langs) > 1 else {}))
        people, embs = new_voices(entry, audio_path, result, job)
        job.begin_save()
        names = entry.get("speaker_names") or {}
        old_json = TRANSCRIPTS_DIR / f"{rec_id}.json"
        before_run = entry.pop("before", None) or {}
        if before_run.get("status") == "done" or old_json.exists():  # 다시 만들기: 덮어쓰기 전 결과를 하나 보관한다
            entry["prev"] = {k: entry.get(k) for k in RESULT_FIELDS} | {k: v for k, v in before_run.items() if k in RESULT_FIELDS}
            for cur, prev in _result_files(rec_id):
                prev.unlink(missing_ok=True)
                if cur.exists():
                    shutil.copyfile(cur, prev)
        entry.pop("pins_lost", None)
        if people:
            # 등록한 목소리로 화자를 정한다. 다시 처리면 직접 정한 줄의 화자는 시각으로 찾아 다시 입힌다
            before = json.loads(old_json.read_text(encoding="utf-8")) if old_json.exists() else {}
            entry.update({**(keep_numbers(entry, before) if before else {}), **voices.apply(entry, before, result, people, *embs)[0]})
            names = entry["speaker_names"] or {}
        elif old_json.exists() and result.get("lines"):
            # 다시 처리: 화자 번호가 새로 매겨지므로 이름과 직접 정한 줄의 화자를 시각으로 찾아 다시 입힌다
            before = json.loads(old_json.read_text(encoding="utf-8"))
            entry.update({**keep_numbers(entry, before), **speakers.carry(entry, before, result)})
            names = entry["speaker_names"] or {}
        fix_terms(result)
        keep_summary_sig(rec_id)  # 다시 처리: 앞서 만든 요약은 그대로 두고, 대화가 바뀌었다고만 알린다

        (TRANSCRIPTS_DIR / f"{rec_id}.txt").write_text(format_transcript(result, names), encoding="utf-8")
        # 구간별 시간/단어/화자까지 담은 원본 결과. 나중에 다시 포맷하거나 검증할 때 쓴다.
        (TRANSCRIPTS_DIR / f"{rec_id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

        clear_undo(rec_id, entry)  # 앞 결과의 되돌리기 기록은 줄이 맞지 않는다 (다시 처리 전으로 돌아가면 함께 돌아온다)
        # voices: 찾아낸 목소리 묶음 수. 녹음 후 화자 수를 고르는 선택지(1~voices)로 쓴다
        entry.update(duration=result.get("duration"), speakers=result.get("speakers"),
                     voices=len(result.get("voices") or []),
                     timing={**result.get("timing", {}), "total": round(time.perf_counter() - started, 3)},
                     processed_at=utc_now())
        for k in ("glossary_update", "summary_error", "summary_fail", "tr_failed", "text_check"):  # 앞서 처리한 결과의 기록
            entry.pop(k, None)
        engs = follow_engines(rec_id, job) if summary_source(rec_id).strip() else []
        entry["status"] = "summarizing" if len(langs) > 1 or engs else "done"
        if engs:
            entry["summary_run"] = engs[0].public()
        if len(langs) > 1:
            entry["translating"] = True
        else:
            entry["lang_check"] = "running"
        upsert_meta(entry)
    except settings.Stopped:
        raise
    except Exception as e:
        job.check()  # 멈추는 중에 난 오류(워커 연결이 끊김 등)는 오류로 남기지 않는다
        process_failed(rec_id, audio_path, job, attempt, e)
        return
    if engs:  # 요약은 받아쓰기 프로그램을 놓은 뒤에 (run_text_job). 그동안에도 [중지]할 수 있게 일은 지금 바꿔 둔다
        job.next = start_job(rec_id, engs)
    else:
        end_job(rec_id, job)
    if len(langs) == 1:
        check_language(rec_id, audio_path, entry["processed_at"])
    elif not engs:
        translate_new_lines(rec_id)  # 요약할 때는 요약이 번역부터 채운다


def follow_engines(rec_id: str, job: Job) -> list[settings.Engine]:
    """글을 다시 만든 뒤 이어서 요약할 AI들. 시작할 때 허락한 순위와 달라졌거나, 묻지 않은 직접 고친 요약이 있으면 요약하지 않는다"""
    engs = settings.engines() if job.then else []
    if not engs or job.then["by"] != ",".join(e.backend for e in engs):
        return []
    if not job.then["over"] and any(s and s.get("edited") for s in read_summaries(rec_id).values()):
        return []
    return engs


def new_voices(entry: dict, audio_path: Path, result: dict, job: Job) -> tuple[dict, tuple | None]:
    """새로 받아쓴 글에 견줄 목소리들과 창마다의 목소리 특징. 등록한 사람이 모자라거나 견주지 못하면 빈 것 (지금 방식 그대로)"""
    entry["voice_match"] = None
    try:
        people = VOICES.ready(entry.get("voice_people"))
        if not people or not result.get("words"):
            return {}, None
        return people, embed_spans(audio_path, [[w["start"], w["end"]] for w in result["words"]], voices.WIN, voices.HOP, join=True, run=job)
    except settings.Stopped:
        raise
    except Exception as e:
        job.check()
        print(f"[voice-notes] {entry['id']} 등록한 목소리와 견주지 못함: {e}")
        entry["voice_match"] = {"error": True}
        return {}, None


def embed_spans(audio_path: Path, spans: list, win: float, hop: float, join: bool = False, run: Job | None = None, timeout: float = power.START_SEC) -> tuple:
    """녹음의 고른 구간에서 (창, 목소리 특징)을 뽑는다 (워커, CPU). 어디에도 저장하지 않는다"""
    if run:
        run.waking = True
    with power.use(run and run.stop, timeout):
        if run:
            run.waking = False
        res = requests.post(f"{WORKER_URL}/embed_spans", timeout=(5, 1800), json={
            "path": str(audio_path.relative_to(DATA_DIR)), "spans": spans, "join": join, "win": win, "hop": hop, "job": run.id if run else ""})
    if res.status_code == 409 and "stopped" in res.text:
        raise settings.Stopped
    res.raise_for_status()
    d = res.json()
    if not d["windows"]:
        raise ValueError("말소리 구간이 없어요")
    return np.array(d["windows"]), np.frombuffer(base64.b64decode(d["embeddings"]), dtype="<f4").reshape(-1, d["dim"])


def hint_context(entry: dict) -> str:
    """받아쓰기 힌트로 줄 제목·내용. 문장보다 낱말 나열이 안전해서(Whisper가 힌트 문장을 이어 쓰려 한다) 줄바꿈과 문장 부호를
    쉼표로 바꾼다. 길이는 워커가 토큰 수로 자른다"""
    text = "\n".join(x for x in (entry.get("title"), entry.get("note")) if x)
    parts = [" ".join(x.split()).strip(" -•*·#\"'") for x in re.split(r"[\n,;:。.!?]+(?=\s|$)|\n", text)]
    return ", ".join(dict.fromkeys(x for x in parts if x))


def fill_translation(rec_id: str, job: Job) -> None:
    """외국어 줄에 빠진 한국어 번역을 채운다 (부르는 쪽이 status를 summarizing으로 둔 동안). 멈추면 번역한 줄까지만 남긴다"""
    path = TRANSCRIPTS_DIR / f"{rec_id}.json"
    patch_meta(rec_id, translating=True)
    failed = None
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        wait_live_done(rec_id, job.stop)
        with power.use(job.stop):
            failed = translate_foreign(result, stop=job.stop)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"[voice-notes] {rec_id} 외국어 줄 번역 실패: {e}")
        failed = untranslated(rec_id)
    patch_meta(rec_id, translating=None, summary_wait=None, tr_failed=failed or None)


def check_language(rec_id: str, audio_path: Path, processed_at: str) -> None:
    """한국어로만 받아쓴 녹음에 외국어가 이어서 들리는지 가볍게 확인해 lang_hint를 남긴다 (화면이 "다시 처리"를 제안한다).
    글을 이미 보여 준 뒤에 돌고, 실패해도 조용히 넘어간다"""
    hint = None
    try:
        wait_live_done()
        with power.use():
            r = requests.post(f"{WORKER_URL}/langcheck", timeout=(5, 900), data={"path": str(audio_path.relative_to(DATA_DIR))})
        r.raise_for_status()
        out = r.json()
        print(f"[voice-notes] {rec_id} 언어 확인: {out}")
        hint = {"langs": out["langs"], "sec": out["sec"], "at": out["at"]} if out["langs"] else None
    except Exception as e:
        print(f"[voice-notes] {rec_id} 언어 확인 실패: {e}")
    with _meta_lock:
        now = get_meta(rec_id)
        if now and now.get("processed_at") == processed_at and now.get("status") in ("done", "summarizing"):  # 그 사이 다시 처리했으면 버린다
            patch_meta(rec_id, lang_check=None, lang_hint=hint)


@app.delete("/api/recordings/{rec_id}/lang-hint")
def close_lang_hint(rec_id: str):
    """"외국어가 들려요" 제안 닫기 (이 녹음에는 다시 띄우지 않는다)"""
    _must_meta(rec_id)
    patch_meta(rec_id, lang_hint=None)
    return {"ok": True}


def wait_live_done(rec_id: str | None = None, stop: threading.Event | None = None) -> None:
    """Ollama(요약·용어집)는 Whisper와 같은 GPU를 쓴다: 실시간 받아쓰기가 밀리지 않게 실시간 녹음이 끝날 때까지 미룬다"""
    waited = 0
    while live_recording_active() and not (stop and stop.is_set()):
        if not waited and rec_id:
            patch_meta(rec_id, summary_wait=True)
        (stop or threading.Event()).wait(5)
        waited += 5


def update_glossary(rec_id: str, transcript: str, eng: settings.Engine | None = None) -> None:
    try:
        wait_live_done()
        result = glossary_ai.ai_update(GLOSSARY, rec_id, transcript, eng)
        patch_meta(rec_id, glossary_update={k: result.get(k) for k in ("status", "added", "confirmed")})
    except Exception as e:
        print(f"[voice-notes] {rec_id} 용어집 갱신 실패: {e}")
        GLOSSARY.record_error(rec_id, str(e)[:300])


def new_slot(old: dict | None, doc: dict) -> dict:
    """새로 만든 요약의 칸. 직접 고친 요약이 있었으면 하나 보관한다 (고친 것이 없으면 앞서 보관한 것을 그대로)"""
    kept = {k: old[k] for k in ("doc", "edited", "first") if k in old} if old and old.get("edited") else (old or {}).get("kept")
    return {"doc": doc, **({"kept": kept} if kept else {})}


def write_summary(rec_id: str, transcript: str, what: str = "both", tz: int = -540, job: Job | None = None) -> None:
    """요약을 만들어 저장한다. what: both(상세를 만들고 거기서 간략을 뽑는다) | detail(상세만) | brief(지금 상세에서 간략만).
    job.engs: 쓸 모델의 순위 (시작할 때 정한 값). 앞의 것으로 만들지 못했을 때만(SummaryError) 다음 것으로 처음부터 다시 만든다:
    상세와 간략에 서로 다른 AI가 섞이지 않게. [중지]를 누르면 넘어가지 않는다.
    다 만든 뒤에 한 번에 저장하므로 도중에 멈추거나 모두 실패하면 앞서 만든 요약이 그대로 남는다.
    실패하면 meta에 이유(summary_error)를 남기고 예외를 내지 않는다 (요약이 안 돼도 받아쓴 글은 정상이어야 한다)"""
    job = job or summary_job(settings.engines() or [settings.local_engine()])
    sig, spk = summary_sig(rec_id), speakers.number_spans(_lines_of(rec_id))

    def step(k, n):
        patch_meta(rec_id, summary_step=[k + 1, n if what == "both" else n - 1])

    def save(**docs):
        with _edit_lock:
            slots = read_summaries(rec_id)
            for kind, doc in docs.items():
                slots[kind] = new_slot(slots[kind], doc)
            write_summaries(rec_id, slots, summary_info=doc["info"])

    def make(eng: settings.Engine, made: dict) -> None:
        if eng.company and eng.backend not in {x["backend"] for x in settings.summary_order()}:  # 만드는 동안 연결을 끊거나 순위에서 뺐다
            raise summary.SummaryError("그 사이 순위에서 빠져 보내지 않았어요")
        if eng.backend == "ollama":
            wait_live_done(rec_id, job.stop)
        job.check()
        patch_meta(rec_id, summary_wait=None)
        entry = _must_meta(rec_id)
        title = entry.get("title") or ""
        after = {"after": [t["name"] for t in tries]} if tries else {}
        if what != "brief":
            day = (parse_utc(entry["created_at"]) - timedelta(minutes=tz)).date()
            detail = summary.make_detail(transcript, title, entry.get("note") or "", day, [t["term"] for t in GLOSSARY.load()["terms"]], step, eng)
            detail.update(sig=sig, spk=spk)
            detail["info"].update(at=utc_now("seconds"), **after)
            made["detail"] = detail
        else:
            detail = read_summaries(rec_id)["detail"]["doc"]
        if what != "detail":
            if what == "both":
                patch_meta(rec_id, summary_step=[detail["info"]["chunks"] + 1] * 2)
            doc, short = summary.make_brief(detail, title, eng)
            doc.update(short=short, sig=detail.get("sig"), spk=detail.get("spk"))
            doc["info"].update(at=utc_now("seconds"), **after)
            made["brief"] = doc

    tries: list[dict] = []  # 만들지 못한 것 {backend, name, why}
    half = None             # 상세까지는 만든 첫 결과
    try:
        for eng in job.engs:
            job.eng, made = eng, {}
            if tries:
                patch_meta(rec_id, summary_step=None, summary_run={**eng.public(), "tries": tries})
            try:
                make(eng, made)
            except summary.SummaryError as e:
                job.check()
                print(f"[voice-notes] {rec_id} 요약 실패 ({eng.label}): {e}")
                tries.append({"backend": eng.backend, "name": eng.name, "why": str(e)[:200]})
                half = half or made.get("detail")
                continue
            job.begin_save()
            save(**made)
            patch_meta(rec_id, summary_error=None, summary_fail=None)
            return
        job.begin_save()
        left = what
        if half and not any(read_summaries(rec_id).values()):  # 앞서 만든 요약이 없으면 상세라도 남기고, 간략만 다시 만들게 한다
            save(detail=half)
            left = "brief"
        why = tries[0]["why"] if len(tries) == 1 else " / ".join(f"{i + 1}순위 {t['name']}: {t['why']}" for i, t in enumerate(tries))
        patch_meta(rec_id, summary_error=why[:700], summary_fail={"by": tries[0]["backend"], "what": left, "tries": tries})
    except settings.Stopped:
        patch_meta(rec_id, summary_error=None, summary_fail=None)
    except Exception as e:  # 프로그램 오류나 저장 실패: 다른 AI로 보낸다고 나아지지 않는다
        print(f"[voice-notes] {rec_id} 요약 실패: {type(e).__name__}: {e}")
        patch_meta(rec_id, summary_error=str(e)[:300], summary_fail={"by": job.eng.backend, "what": what})


def resummarize(rec_id: str, what: str = "both", tz: int = -540, job: Job | None = None) -> None:
    """"요약 만들기": 빠진 번역을 채우고 요약한 뒤, 이 글로 아직 안 했으면 용어집도 갱신한다.
    Ollama 모델은 이 일이 모두 끝나거나 멈춘 뒤에 내린다"""
    with power.ollama():
        _resummarize(rec_id, what, tz, job)


def _resummarize(rec_id: str, what: str, tz: int, job: Job | None) -> None:
    job = job or start_job(rec_id, settings.engines() or [settings.local_engine()])
    local = next((e for e in job.engs if e.backend == "ollama"), None) or settings.local_engine()  # 용어집은 늘 Ollama로
    try:
        if what != "brief" and untranslated(rec_id) and (get_meta(rec_id) or {}).get("mode") != "translate":
            fill_translation(rec_id, job)
        write_summary(rec_id, summary_source(rec_id), what, tz, job)
    finally:
        end_job(rec_id, job)
        patch_meta(rec_id, status="done", summary_wait=None, summary_step=None, summary_run=None)
    if job.stop.is_set():
        return
    entry = get_meta(rec_id) or {}
    # 다음 녹음부터 더 정확히 받아쓰도록 이 글로 용어집을 갱신한다 (실패해도 녹음에는 영향 없음). 요약만 다시 만들 때는
    # 같은 용어를 또 세지 않게 건너뛴다. 번역 녹음은 전과 같이 하지 않는다
    if entry.get("mode") != "translate" and (entry.get("glossary_update") or {}).get("status") in (None, "error"):
        txt = TRANSCRIPTS_DIR / f"{rec_id}.txt"
        update_glossary(rec_id, txt.read_text(encoding="utf-8") if txt.exists() else "", local)


@app.post("/api/recordings/{rec_id}/summary")
def remake_summary(rec_id: str, background_tasks: BackgroundTasks, what: str = "both", tz: int = -540, by: str = "", local: bool = False):
    """요약 만들기·다시 만들기 (받아쓴 내용은 그대로). by: 화면이 보여 준 순위 "claude,ollama"(설정이 그 사이 바뀌었으면 보내지 않고 다시 묻는다).
    local=1: 이번 한 번만 이 Mac의 모델로 (순위의 Claude·Codex가 모두 실패했을 때). what: both(상세와 간략) | detail(상세만) | brief(지금 상세에서 간략만)
    tz: 브라우저 Date.getTimezoneOffset(). 대화의 "내년", "19일까지"를 녹음한 날에 맞춰 읽는 데 쓴다"""
    engs = [settings.local_engine()] if local else settings.engines()
    if not engs:
        raise HTTPException(409, "요약이 꺼져 있어요 (SUMMARY_BACKEND=off)")
    if local and not settings.is_this_mac(engs[0].url) and not any(e.backend == "ollama" for e in settings.engines()):
        raise HTTPException(409, "다른 컴퓨터의 Ollama는 'AI 연결'의 순위에 넣어야 쓸 수 있어요")
    if by and not local and by != ",".join(e.backend for e in engs):
        raise HTTPException(409, f"요약에 쓸 AI의 순위가 {' → '.join(e.name for e in engs)}(으)로 바뀌었어요. 확인하고 다시 눌러 주세요")
    if what not in ("both", "detail", "brief"):
        raise HTTPException(400, "what은 both, detail, brief 중 하나예요")
    with _meta_lock:  # 두 번 눌러도 한 번만
        if _must_meta(rec_id).get("status") != "done":
            raise HTTPException(409, "텍스트로 만든 녹음만 요약할 수 있어요")
        if not summary_source(rec_id).strip():
            raise HTTPException(409, "받아쓴 내용이 없어 요약할 수 없어요")
        if what == "brief" and not read_summaries(rec_id)["detail"]:
            raise HTTPException(409, "상세 요약이 있어야 간략 요약을 뽑을 수 있어요")
        if what == "brief":
            info = read_summaries(rec_id)["detail"]["doc"].get("info") or {}
            engs = summary.same_maker(info, engs)
            if not engs:
                raise HTTPException(409, f"상세를 만든 AI({info.get('model') or info['backend']})가 지금 순위에 없어요. 간략만 만들면 서로 다른 AI가 섞이니, ⋯ 메뉴의 '요약 다시 만들기'로 둘 다 만들어 주세요")
        patch_meta(rec_id, status="summarizing", summary_error=None, summary_fail=None, text_check=None, summary_run=engs[0].public())
        job = start_job(rec_id, engs)
    background_tasks.add_task(resummarize, rec_id, what, max(-840, min(840, tz)), job)
    return {"id": rec_id, "status": "summarizing"}


@app.post("/api/recordings/{rec_id}/stop")
def stop_recording_job(rec_id: str):
    """글 만들기(차례 기다림·화자 나누기·번역 포함)나 요약을 멈춘다. 녹음과 앞서 만든 글·요약은 그대로 남는다.
    답이 오면 멈추기 시작한 것이고, 정말 멈추면 status가 recorded나 done으로 돌아간다 (그동안 GET의 stopping이 참)"""
    _must_meta(rec_id)
    with _job_lock:
        job = JOBS.get(rec_id)
        if job is None or job.saving:
            raise HTTPException(409, "방금 끝났거나 멈출 수 있는 일이 없어요")
        job.stop.set()
    if job.eng:
        summary.stop(job.eng)
    else:
        worker_stop(job)
    return {"ok": True}


def run_text_job(rec_id: str, audio_path: Path, job: Job, wait: bool = True) -> None:
    """글 만들기를 끝까지 한다. 멈추면 시작하기 전 상태로"""
    with power.use(wake=False):  # 받아쓰기와 외국어 확인 사이에 워커가 꺼졌다 켜지지 않게
        _run_text_job(rec_id, audio_path, job, wait)
    if job.next:
        resummarize(rec_id, "both", job.then["tz"], job.next)


def _run_text_job(rec_id: str, audio_path: Path, job: Job, wait: bool) -> None:
    try:
        # 실시간 받아쓰기 중이면 GPU를 뺏지 않게 끝날 때까지 기다린다 (워커는 실시간 때문에 정밀 처리를 끊지는 않는다)
        while wait and live_recording_active() and not job.stop.wait(5):
            pass
        process_recording(rec_id, audio_path, job)
    except settings.Stopped:
        undo_text_job(rec_id)
    finally:
        end_job(rec_id, job)


def undo_text_job(rec_id: str) -> None:
    """글 만들기를 시작하기 전 상태로 (파일은 아직 바꾸지 않았다). 앞서 만든 글이 없으면 "녹음됨"으로"""
    with _meta_lock:
        entry = get_meta(rec_id)
        if entry is None:
            return
        before = entry.pop("before", None) or {}
        status = before.pop("status", None)
        if status not in ("recorded", "done"):  # 실패한 녹음을 다시 시도하던 중
            status = "done" if (TRANSCRIPTS_DIR / f"{rec_id}.json").exists() else "recorded"
        entry = {**entry, **before, "status": status, "error": None, "attempts": None}
        upsert_meta({k: v for k, v in entry.items() if v is not None})


def before_text_job(entry: dict) -> dict:
    """멈추거나 실패했을 때 돌아갈 값. 실패한 뒤 다시 하는 것이면 처음 것을 그대로 쓴다"""
    return entry.get("before") or {k: entry.get(k) for k in ("status", "stt_langs", "lang_hint", "interrupted")}


def process_failed(rec_id: str, audio_path: Path, job: Job, attempt: int, e: Exception) -> None:
    if attempt < MAX_ATTEMPTS:
        print(f"[voice-notes] {rec_id} 처리 실패({attempt}/{MAX_ATTEMPTS}), 재시도합니다: {e}")
        job.stop.wait(3)
        process_recording(rec_id, audio_path, job, attempt=attempt + 1)
    else:
        patch_meta(rec_id, status="error", error=str(e))


def find_audio_path(rec_id: str) -> Path | None:
    for p in RECORDINGS_DIR.glob(f"{rec_id}.*"):
        if not p.name.endswith((".16k.wav", ".pcm")):
            return p
    return None


@app.post("/api/recordings")
def create_recording(
    audio: UploadFile = File(...),
    num_speakers: int = Form(0),  # 0이면 자동 추정
    stt_langs: str = Form("ko"),  # 회의 언어: ko | ko,ja | ko,ja,en
    title: str = Form(""),
    note: str = Form(""),
):
    """녹음을 저장만 한다. 글은 POST .../transcribe로 만든다"""
    picked = parse_stt_langs(stt_langs)
    rec_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    ext = ".webm"
    if audio.content_type and "mp4" in audio.content_type:
        ext = ".mp4"
    elif audio.content_type and "ogg" in audio.content_type:
        ext = ".ogg"

    audio_path = RECORDINGS_DIR / f"{rec_id}{ext}"
    audio_path.write_bytes(audio.file.read())

    entry = {
        "id": rec_id,
        "created_at": utc_now(),
        "status": "recorded",
        "num_speakers": num_speakers or None,
        **({"stt_langs": picked} if picked else {}),
        **{k: v for k, v in note_fields(title, note).items() if v},
    }
    upsert_meta(entry)
    return {"id": rec_id, "status": "recorded"}


@app.post("/api/recordings/{rec_id}/transcribe")
def make_transcript(rec_id: str, background_tasks: BackgroundTasks, langs: str = Form(""), num_speakers: int = Form(-1)):
    """"텍스트로 만들기": 저장만 해 둔 녹음을 받아쓴다. langs·num_speakers를 비우면 녹음할 때 고른 것"""
    with _meta_lock:  # 두 번 눌러도 한 번만
        entry = _must_meta(rec_id)
        if entry.get("status") != "recorded":
            raise HTTPException(409, "이미 텍스트로 만들었거나 처리하는 중이에요")
        if live_recording_active():
            raise HTTPException(409, "녹음이 끝난 뒤에 해 주세요")
        audio_path = find_audio_path(rec_id)
        if audio_path is None:
            raise HTTPException(404, "원본 음성 파일을 찾을 수 없어요")
        entry = {**entry, "before": {"status": "recorded", "interrupted": entry.get("interrupted")}, "status": "queued",
                 "stt_langs": parse_stt_langs(langs) if langs else entry.get("stt_langs")}
        if num_speakers >= 0:
            entry["num_speakers"] = num_speakers or None
        upsert_meta(entry)
        job = start_job(rec_id)
    background_tasks.add_task(run_text_job, rec_id, audio_path, job)
    return {"id": rec_id, "status": "queued"}


# ---------- 녹음 파일 올리기 (조각 업로드) ----------
# POST /api/uploads → PUT /api/uploads/{uid}?offset=N (8MB씩, 끊기면 GET으로 받은 크기를 보고 이어서) → POST .../finish
def _upload_dir(uid: str) -> Path:
    if not uid.isalnum():
        raise HTTPException(400, "bad id")
    d = UPLOADS_DIR / uid
    if not (d / "info.json").exists():
        raise HTTPException(404, "올리던 파일이 없어요 (하루가 지나 지워졌을 수 있어요). 처음부터 다시 올려 주세요.")
    return d


@app.post("/api/uploads")
def start_upload(filename: str = Form(...), size: int = Form(...), num_speakers: int = Form(0), stt_langs: str = Form("ko"),
                 title: str = Form(""), note: str = Form("")):
    picked = parse_stt_langs(stt_langs)
    ext = Path(filename).suffix.lower()
    if ext not in UPLOAD_EXTS:
        raise HTTPException(415, f"지원하지 않는 형식이에요 ({ext or '확장자 없음'}). 녹음·음원·동영상 파일을 올려 주세요.")
    if size <= 0 or size > UPLOAD_MAX:
        raise HTTPException(413, f"파일이 너무 커요 (최대 {UPLOAD_MAX // 1024 // 1024}MB)")
    uid = uuid.uuid4().hex
    d = UPLOADS_DIR / uid
    d.mkdir()
    (d / "data").touch()
    (d / "info.json").write_text(json.dumps({"filename": Path(filename).name[:200], "size": size, "ext": ext,
                                             "num_speakers": num_speakers, "stt_langs": picked,
                                             **note_fields(title, note)}, ensure_ascii=False), encoding="utf-8")
    return {"upload_id": uid, "chunk_size": UPLOAD_CHUNK, "received": 0}


@app.get("/api/uploads/{uid}")
def upload_status(uid: str):
    d = _upload_dir(uid)
    return {"upload_id": uid, "received": (d / "data").stat().st_size, "chunk_size": UPLOAD_CHUNK}


@app.put("/api/uploads/{uid}")
async def upload_chunk(uid: str, offset: int, request: Request):
    d = _upload_dir(uid)
    info = json.loads((d / "info.json").read_text(encoding="utf-8"))
    part = d / "data"
    have = part.stat().st_size
    if offset != have:
        # 앞 조각이 빠졌거나 이미 받은 조각: 받은 크기를 알려 주면 브라우저가 거기서부터 다시 보낸다
        raise HTTPException(409, detail={"received": have})
    written = 0
    with part.open("ab") as f:
        async for chunk in request.stream():
            written += len(chunk)
            if written > UPLOAD_CHUNK * 2 or have + written > info["size"]:
                f.truncate(have)
                raise HTTPException(413, "조각이 너무 커요")
            f.write(chunk)
    return {"received": have + written}


@app.post("/api/uploads/{uid}/finish")
def finish_upload(uid: str, background_tasks: BackgroundTasks):
    d = _upload_dir(uid)
    info = json.loads((d / "info.json").read_text(encoding="utf-8"))
    got = (d / "data").stat().st_size
    if got != info["size"]:
        raise HTTPException(409, detail={"received": got, "message": "아직 다 올리지 않았어요"})
    rec_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    orig = ORIGINALS_DIR / f"{rec_id}{info['ext']}"
    (d / "data").replace(orig)
    shutil.rmtree(d, ignore_errors=True)
    upsert_meta({"id": rec_id, "created_at": utc_now(), "status": "converting", "source": "upload",
                 "filename": info["filename"], "file_size": info["size"], "num_speakers": info["num_speakers"] or None,
                 **{k: info[k] for k in ("stt_langs", "title", "note") if info.get(k)}})
    background_tasks.add_task(convert_upload, rec_id, orig)
    return {"id": rec_id, "status": "converting"}


def convert_upload(rec_id: str, orig: Path) -> None:
    """워커가 원본에서 소리만 뽑아 16kHz wav로 바꾼다 (컨테이너엔 ffmpeg가 없음). 글은 사용자가 버튼을 누르면 만든다"""
    wav = RECORDINGS_DIR / f"{rec_id}.wav"
    try:
        with power.use():
            res = requests.post(f"{WORKER_URL}/convert", timeout=(5, 3600), data={
                "src": str(orig.relative_to(DATA_DIR)), "dst": str(wav.relative_to(DATA_DIR))})
    except power.Failed as e:
        res, why = None, str(e)
    except requests.RequestException as e:
        res, why = None, f"받아쓰기 프로그램이 답하지 않았어요 ({type(e).__name__})"
    if res is not None and not res.ok:
        try:
            why = res.json().get("detail") or res.text[:300]
        except ValueError:
            why = res.text[:300]
    if res is None or not res.ok:
        patch_meta(rec_id, status="error", error=f"파일 변환 실패: {why}")
        return
    patch_meta(rec_id, status="recorded", duration=res.json()["duration"], error=None)


@app.post("/api/recordings/partial")
def transcribe_partial(
    audio: UploadFile = File(...),
    model: str = Form("preview"),  # 하위 호환용. 워커는 모델 하나로 미리보기/최종을 모두 처리한다
    tail_seconds: float = Form(6.0),
):
    suffix = ".mp4" if audio.content_type and "mp4" in audio.content_type else ".webm"
    tmp = DATA_DIR / f".partial_{uuid.uuid4().hex}{suffix}"
    tmp.write_bytes(audio.file.read())
    try:
        result = call_worker(tmp, language="ko", tail_seconds=max(1.0, tail_seconds))
        return {"text": result.get("text", "")}
    except Exception as e:
        print(f"[voice-notes] 실시간 미리보기 전사 실패: {e}")
        return {"text": ""}
    finally:
        tmp.unlink(missing_ok=True)


# ---------- 다시 처리 / 되돌리기 ----------
# 끝난 녹음을 지금 용어집·거르기·VAD 건너뛰기로 처음부터 다시 받아쓴다. 덮어쓰기 전 결과를 직전 1개 보관한다.
RESULT_FIELDS = ("speakers", "voices", "timing", "processed_at", "glossary_update", "summary_info", "summary_error", "speaker_names", "speaker_anchors",
                 "brief", "summary_title", "stt_langs", "tr_failed", "summary_orig", "summary_sig", "names_dropped", "pins_lost", "summary_spk", "undo", "voice_match", "text_check")


def _result_files(rec_id: str, suffix: str = "") -> list[tuple[Path, Path]]:
    """(지금 파일, 보관 파일)"""
    return [(TRANSCRIPTS_DIR / f"{rec_id}.json", TRANSCRIPTS_DIR / f"{rec_id}.prev.json"),
            (TRANSCRIPTS_DIR / f"{rec_id}.txt", TRANSCRIPTS_DIR / f"{rec_id}.prev.txt"),
            (TRANSCRIPTS_DIR / f"{rec_id}.undo.json", TRANSCRIPTS_DIR / f"{rec_id}.prev.undo.json"),
            (SUMMARIES_DIR / f"{rec_id}.txt", SUMMARIES_DIR / f"{rec_id}.prev.txt"),
            (SUMMARIES_DIR / f"{rec_id}.json", SUMMARIES_DIR / f"{rec_id}.prev.json")]


def live_recording_active() -> bool:
    return any(not s.record_only for s in SESSIONS.values())


@app.post("/api/recordings/{rec_id}/reprocess")
def reprocess_recording(rec_id: str, background_tasks: BackgroundTasks, langs: str = Form(""), by: str = Form(""), over: bool = Form(False),
                        tz: int = Form(-540)):
    """langs: 받아쓸 언어(ko | ko,ja | ko,ja,en). 비우면 지난번에 고른 것(없으면 한국어).
    by: 화면이 보여 준 요약 순위. 있으면 다 만든 뒤 새 글로 요약까지 한다 (비우면 글만). over: 직접 고친 요약도 새 요약으로 바꾼다"""
    if by and by != ",".join(e.backend for e in settings.engines()):
        raise HTTPException(409, "요약에 쓸 AI의 순위가 바뀌었어요. 화면을 새로 고친 뒤 다시 눌러 주세요")
    with _meta_lock:  # 두 번 눌러도 한 번만
        entry = _must_meta(rec_id)
        if entry.get("status") not in ("done", "error"):
            raise HTTPException(409, "처리가 끝난 녹음만 다시 처리할 수 있어요")
        if live_recording_active():
            raise HTTPException(409, "녹음이 끝난 뒤에 해 주세요")
        if entry.get("mode") == "translate":
            # 다시 처리는 한국어 정밀 처리라 번역 녹음의 영어 줄과 번역을 덮어쓴다 (언어 감지 정밀 처리는 아직 없음)
            raise HTTPException(409, "실시간 번역 녹음은 아직 다시 처리할 수 없어요")
        picked = parse_stt_langs(langs) if langs else entry.get("stt_langs")
        audio_path = find_audio_path(rec_id)
        if audio_path is None:
            raise HTTPException(404, "원본 음성 파일을 찾을 수 없어요")
        # 앞 결과는 새 글이 다 만들어져 덮어쓰기 직전에 보관한다 (process_recording). 멈추면 아무것도 바뀌지 않는다
        entry = {**entry, "before": before_text_job(entry), "status": "queued", "stt_langs": picked}
        for k in ("error", "lang_check", "lang_hint"):
            entry.pop(k, None)
        upsert_meta(entry)
        job = start_job(rec_id)
        job.then = {"by": by, "over": over, "tz": max(-840, min(840, tz))} if by else None
    background_tasks.add_task(run_text_job, rec_id, audio_path, job)
    return {"id": rec_id, "status": "queued"}


@app.post("/api/recordings/{rec_id}/restore")
def restore_recording(rec_id: str):
    """다시 처리하기 전 결과로 되돌린다 (보관본은 쓰고 나면 지운다)."""
    entry = get_meta(rec_id)
    if entry is None:
        raise HTTPException(404, "not found")
    if entry.get("status") == "error" and (entry.get("before") or {}).get("status") == "done":  # 다시 만들다 실패했다: 앞 글은 그대로 있다
        undo_text_job(rec_id)
        return get_recording(rec_id)
    if not entry.get("prev") or entry.get("status") not in ("done", "error"):
        raise HTTPException(409, "되돌릴 이전 결과가 없어요")
    for cur, prev in _result_files(rec_id):
        if prev.exists():
            prev.replace(cur)
        else:
            cur.unlink(missing_ok=True)
    entry = {**entry, **dict.fromkeys(RESULT_FIELDS), **entry["prev"], "status": "done"}
    entry.pop("prev")
    entry.pop("error", None)
    upsert_meta(entry, keep_sticky=False)  # 짧은 요약·제목도 보관해 둔 것으로 (이름·목록은 entry에 지금 값 그대로)
    return get_recording(rec_id)


@app.post("/api/recordings/{rec_id}/retry")
def retry_recording(rec_id: str, background_tasks: BackgroundTasks):
    entry = get_meta(rec_id)
    if entry is None:
        raise HTTPException(404, "not found")
    audio_path = find_audio_path(rec_id)
    if audio_path is None:
        # 올린 파일의 변환이 실패했던 경우: 원본으로 다시 변환부터
        orig = next(ORIGINALS_DIR.glob(f"{rec_id}.*"), None)
        if orig is None:
            raise HTTPException(404, "원본 음성 파일을 찾을 수 없어요")
        upsert_meta({**entry, "status": "converting", "error": None})
        background_tasks.add_task(convert_upload, rec_id, orig)
        return {"id": rec_id, "status": "converting"}

    if entry.get("mode") == "translate":
        # 실시간 결과가 이미 최종본이다: 요약은 버튼으로 만든다. 결과가 없으면(녹음 중 서버가 재시작됨) 아래에서 받아쓴다
        if (TRANSCRIPTS_DIR / f"{rec_id}.json").exists():
            patch_meta(rec_id, status="done", error=None)
            return {"id": rec_id, "status": "done"}

    with _meta_lock:
        entry = _must_meta(rec_id)
        if _busy(entry):
            raise HTTPException(409, "이미 처리하는 중이에요")
        upsert_meta({**entry, "before": before_text_job(entry), "status": "transcribing"})
        job = start_job(rec_id)
    background_tasks.add_task(run_text_job, rec_id, audio_path, job, False)

    return {"id": rec_id, "status": "transcribing"}


@app.post("/api/recordings/{rec_id}/speakers")
def set_speakers(rec_id: str, background_tasks: BackgroundTasks, num_speakers: int = Form(0), dry: bool = Form(False)):
    """녹음 후 화자 수를 바꾼다 (0이면 자동). 정밀 처리가 찾아 둔 목소리 묶음만 다시 묶으므로 다시 받아쓰지 않는다.
    직접 정한 줄의 화자와 이름은 시각으로 찾아 다시 입힌다. dry: 바꾸지 않고 무엇이 이어지고 사라지는지만 센다"""
    if not _load_result(rec_id)[1].get("voices"):
        raise HTTPException(409, "목소리 묶음 정보가 없는 예전 기록이에요. 다시 처리하면 화자 수를 바꿀 수 있어요")
    try:
        with power.use(timeout=60):  # 켜지기를 기다리는 동안 다른 고치기를 막지 않게 _edit_lock보다 먼저
            return _set_speakers(rec_id, background_tasks, num_speakers, dry)
    except (power.Failed, requests.ConnectionError) as e:
        raise HTTPException(503, str(e) if isinstance(e, power.Failed) else "받아쓰기 프로그램이 답하지 않았어요. 다시 눌러 주세요") from e


def _set_speakers(rec_id: str, background_tasks: BackgroundTasks, num_speakers: int, dry: bool):
    with _edit_lock:
        entry, result, json_path = _load_result(rec_id)
        res = requests.post(f"{WORKER_URL}/regroup", timeout=(5, 60), json={
            "voices": result["voices"], "words": result["words"], "num_speakers": max(0, num_speakers)})
        res.raise_for_status()
        old, old_lines = dict(result), result.get("lines") or []
        cache = {(ln.get("lang"), ln["text"]): ln["tr"] for ln in old_lines if ln.get("tr")}
        result.update(res.json())  # lines를 words로 다시 만들었으므로 용어 고치기도 다시 한다
        speakers.absorb_removed(result)
        fields = speakers.carry(entry, old, result)
        speakers.absorb_removed(result)  # carry가 낱말로 다시 나눈 줄도
        if dry:
            now = {(ln["start"], ln["end"]) for ln in result["lines"]}
            texts = [ln for ln in old_lines if ln.get("before_edit")]
            return {"speakers": result["speakers"], "pins": sum(bool(ln.get("edited")) for ln in old_lines),
                    "pins_lost": len(fields["pins_lost"] or []), "names_dropped": fields["names_dropped"] or [],
                    "texts": len(texts), "texts_lost": sum((ln["start"], ln["end"]) not in now for ln in texts)}
        fix_terms(result)
        glossary_fix.carry_edits(old, result)  # 시각이 그대로인 줄은 직접 고친 글을 이어받는다
        left = translate_foreign(result, cache, local_only=True)  # 앞서 번역한 줄은 다시 쓰고, 새로 생긴 줄은 뒤에서 번역한다
        # 요약은 그대로 두고 화면이 "대화가 바뀌었어요"라고 알린다. 새로 생긴 외국어 줄만 번역한다
        _save_result(rec_id, result, json_path, "화자 수 바꾸기", num_speakers=num_speakers or None, voice_match=None, **fields,
                     **({"status": "summarizing", "translating": True} if left else {}))
    if left:
        background_tasks.add_task(translate_new_lines, rec_id)
    return get_recording(rec_id)


# ---------- 등록한 목소리 (server/voices.py) ----------
# 모두 이 노트북에서만. 목소리 특징은 data/voices.json과 이 서버의 메모리에만 있고 응답에 넣지 않는다
VOICE_LOCAL = here("목소리 등록은 이 노트북에서 localhost 주소로 열었을 때만 할 수 있어요")
_voice_clips: dict[str, list[dict]] = {}           # 회의마다 들려줄 구간 (목소리 특징까지). 최근 두 회의만
_voice_windows: dict[tuple, tuple] = {}            # (하는 일, 회의)마다 (열쇠, 창, 목소리 특징). 미리 보고 바로 적용하거나 창을 닫았다 열 때 다시 뽑지 않게


@dataclass
class VoiceRun(Job):
    """목소리 특징을 뽑는 일 하나. 같은 것을 또 누르면(창을 닫았다 열거나 새로고침) 새로 시작하지 않고 이 일의 결과를 함께 기다린다"""
    key: tuple = ()
    got: Future = field(default_factory=Future)


_voice_runs: dict[tuple, VoiceRun] = {}            # (하는 일 "open"|"match", 회의) → 지금 도는 것


def _keep_last(d: dict, key, value, n: int = 2) -> None:
    d.pop(key, None)
    d[key] = value
    while len(d) > n:
        d.pop(next(iter(d)))


def _voice_ready(rec_id: str, request: Request) -> tuple[dict, dict, Path]:
    """목소리를 뽑을 수 있는 회의인지 보고 (meta, 결과, 소리 파일)을 준다"""
    _only_this_mac(request, VOICE_LOCAL)
    if SESSIONS:
        raise HTTPException(409, "녹음이 끝난 뒤에 해 주세요")
    entry, result, _ = _load_result(rec_id)
    path = find_audio_path(rec_id)
    if path is None:
        raise HTTPException(409, "음성 파일이 없는 회의예요")
    if not result.get("words") or not result.get("lines"):
        raise HTTPException(409, "낱말 시각이 없는 예전 기록이에요. 텍스트를 다시 만들면 할 수 있어요")
    return entry, result, path


def _ask_voices(kind: str, rec_id: str, path: Path, spans: list, win: float, hop: float, join: bool = False) -> tuple:
    """(창, 목소리 특징). 앞서 뽑은 것이 있으면 그대로 쓰고, 같은 것을 뽑는 중이면 그 결과를 함께 쓴다"""
    at, key = (kind, rec_id), (path.stat().st_mtime_ns, spans)
    while True:
        with _job_lock:
            if _voice_windows.get(at, (None,))[0] == key:
                return _voice_windows[at][1:]
            run = _voice_runs.get(at)
            if run is None:
                run = _voice_runs[at] = VoiceRun(key=key)
                break
            same = run.key == key and not run.stop.is_set()
        if same:
            return run.got.result()
        run.got.exception()  # 다른 글로 하던 것이나 취소하는 중인 것: 끝나기를 기다렸다가 새로 한다
    found, error = None, None
    try:
        found = embed_spans(path, spans, win, hop, join, run=run, timeout=90)
    except settings.Stopped:
        pass
    except (power.Failed, ValueError) as e:
        error = HTTPException(503, str(e))
    except Exception as e:
        print(f"[voice-notes] {rec_id} 목소리 특징을 뽑지 못함: {e}")
        error = HTTPException(503, "받아쓰기 프로그램이 답하지 않았어요. 다시 눌러 주세요")
    with _job_lock:
        _voice_runs.pop(at)
        if run.stop.is_set():  # 취소하라는 말에 답했으면 다 뽑았더라도 취소다
            error = HTTPException(409, "취소했어요. 바뀐 것은 없어요")
        elif found:
            _keep_last(_voice_windows, at, (key, *found), 4)
    if error:
        run.got.set_exception(error)
        raise error
    run.got.set_result(found)
    return found


@app.get("/api/recordings/{rec_id}/voices/progress")
def voice_progress(rec_id: str, kind: str, request: Request):
    """도는 일의 단계: waking(받아쓰기 프로그램 켜는 중) | voices(목소리 살펴보는 중, 알면 done/total) | 빈 글자(뽑는 중이 아님)"""
    _only_this_mac(request, VOICE_LOCAL)
    run = _voice_runs.get((kind, rec_id))
    if run is None:
        return {"stage": ""}
    out = {"stage": "waking" if run.waking else "voices", "sec": round(time.monotonic() - run.at)}
    p = None if run.waking else worker_progress(run)
    return {**out, "done": p["done"], "total": p["total"]} if p and p.get("total") else out


class VoiceCancel(BaseModel):
    kind: str


@app.post("/api/recordings/{rec_id}/voices/cancel")
def voice_cancel(rec_id: str, body: VoiceCancel, request: Request):
    """목소리 살펴보기를 멈춘다. 기다리던 요청은 409로 끝나고 회의는 바뀌지 않는다"""
    _only_this_mac(request, VOICE_LOCAL)
    with _job_lock:
        run = _voice_runs.get((body.kind, rec_id))
        if run is None:
            raise HTTPException(409, "거의 다 끝나서 취소할 수 없어요")
        run.stop.set()
    worker_stop(run)
    return {"ok": True}


@app.get("/api/voices")
def voice_book(request: Request):
    """등록한 사람과 구간 (시각만. 목소리 특징은 주지 않는다)"""
    _only_this_mac(request, VOICE_LOCAL)
    return VOICES.view()


@app.delete("/api/voices")
def voice_clear(request: Request, name: str = ""):
    """name: 그 사람만, 비우면 모두 지우기. 회의의 이름과 글은 그대로다"""
    _only_this_mac(request, VOICE_LOCAL)

    def f(d):
        if name:
            d["people"].pop(name, None)
        else:
            d["people"], d["skip"] = {}, {}
            _voice_clips.clear()
            _voice_windows.clear()
    VOICES.change(f)
    return VOICES.view()


class VoiceName(BaseModel):
    name: str
    to: str


@app.post("/api/voices/rename")
def voice_rename(body: VoiceName, request: Request):
    _only_this_mac(request, VOICE_LOCAL)
    to = _voice_name(body.to)

    def f(d):
        if body.name not in d["people"]:
            raise HTTPException(404, "등록한 사람이 없어요")
        if to != body.name and to in d["people"]:
            raise HTTPException(409, f"'{to}'은(는) 이미 등록한 이름이에요. 구간마다 사람을 바꿔 주세요")
        d["people"][to] = d["people"].pop(body.name)
    VOICES.change(f)
    return VOICES.view()


def _voice_name(name: str) -> str:
    name = _speaker_name(name)
    if not name or speakers.is_unknown(name):
        raise HTTPException(400, "이름을 적어 주세요")
    return name


@app.post("/api/voices/clips/{clip_id}")
def voice_move(clip_id: str, request: Request, name: str = Form("")):
    """등록한 구간을 다른 사람 것으로 옮긴다. 비우면 뺀다"""
    _only_this_mac(request, VOICE_LOCAL)
    to = _voice_name(name) if name else ""

    def f(d):
        clip = next((c for cs in d["people"].values() for c in cs if c["id"] == clip_id), None)
        if clip is None:
            raise HTTPException(404, "이미 뺀 구간이에요")
        for who, cs in d["people"].items():
            d["people"][who] = [c for c in cs if c is not clip]
        if to:
            d["people"].setdefault(to, []).append(clip)
    VOICES.change(f)
    return VOICES.view()


def _voice_screen(rec_id: str, more: str = "") -> dict:
    """등록 화면: 남은 구간(아직 모자란 사람의 말부터)과 지금까지 모은 것. more: 이미 다 모인 이 사람의 구간을 준다"""
    done = VOICES.done(rec_id)
    left = [c for c in _voice_clips.get(rec_id) or [] if not any(c["start"] < b and a < c["end"] for a, b in done)]
    show, hidden = VOICES.pick(left, more)
    return {**VOICES.view(), "hidden": hidden, "clips": [{k: c[k] for k in ("start", "end", "text")} | {"short": c["end"] - c["start"] < voices.CLIP_MIN} for c in show]}


def _voice_elsewhere(entry: dict, names: list[str]) -> list[dict]:
    """모자란 사람의 말이 더 있을 만한 다른 회의 (사람마다 둘까지). 화자 이름표로 어림하는 것이라 들을 곳을 고르는 참고로만 쓴다"""
    def said(rec: str, table: dict) -> dict[str, float]:
        try:
            lines = json.loads((TRANSCRIPTS_DIR / f"{rec}.json").read_text(encoding="utf-8")).get("lines") or []
        except (OSError, ValueError):
            return {}
        out: dict[str, float] = {}
        for ln in lines:
            n = table.get(str(ln["speaker"]))
            if n in names:
                out[n] = out.get(n, 0.0) + ln["end"] - ln["start"]
        return out
    here, found = said(entry["id"], entry.get("speaker_names") or {}), []
    for m in read_meta():
        table = m.get("speaker_names") or {}
        if m["id"] == entry["id"] or m.get("deleted_at") or m.get("status") != "done" or m.get("mode") == "translate" \
                or not set(table.values()) & set(names) or find_audio_path(m["id"]) is None:
            continue
        found += [{"name": n, "rec": m["id"], "at": m["created_at"], "sec": round(s), "more": s > here.get(n, 0.0)}
                  for n, s in said(m["id"], table).items() if s >= voices.LITTLE_SEC]
    return [f for n in names for f in sorted((f for f in found if f["name"] == n), key=lambda f: -f["sec"])[:2]]


@app.post("/api/recordings/{rec_id}/voices/open")
def voice_open(rec_id: str, request: Request):
    """등록 화면 열기: 길고 또렷한 구간을 골라 목소리 특징을 미리 한 번에 뽑아 둔다 (누를 때마다 기다리지 않게)"""
    entry, result, path = _voice_ready(rec_id, request)
    clips = voices.candidates(result, VOICES.done(rec_id))
    if clips:
        wins, embs = _ask_voices("open", rec_id, path, [[c["start"], c["end"]] for c in clips], voices.CLIP_WIN, voices.CLIP_HOP)
        clips = voices.clip_vectors(clips, wins, embs)
    _keep_last(_voice_clips, rec_id, clips)
    used = [n for m in read_meta() if not m.get("deleted_at") for n in (m.get("speaker_names") or {}).values()]
    mine = [*speakers.attendees(entry.get("note") or ""), *(entry.get("speaker_names") or {}).values(), *used]
    screen = _voice_screen(rec_id)
    ready = {p["name"] for p in screen["people"] if p["ready"]}
    few = [n for n in dict.fromkeys([*mine[:len(mine) - len(used)], *(p["name"] for p in screen["people"])]) if n not in ready and not speakers.is_unknown(n)]
    return {**screen, "suggest": [n for n in dict.fromkeys(mine) if not speakers.is_unknown(n)][:12], "elsewhere": _voice_elsewhere(entry, few)}


class VoiceMore(BaseModel):
    more: str = ""


@app.post("/api/recordings/{rec_id}/voices/more")
def voice_more(rec_id: str, body: VoiceMore, request: Request):
    """빼 둔 구간 가운데 한 사람의 것 (더 등록하기), 비우면 모자란 사람을 찾는 순서로. 아무것도 저장하지 않는다"""
    _only_this_mac(request, VOICE_LOCAL)
    if rec_id not in _voice_clips:
        raise HTTPException(409, "목소리 등록을 다시 열어 주세요")
    return _voice_screen(rec_id, body.more)


class VoiceClip(BaseModel):
    start: float
    end: float
    name: str = ""        # 비우면 "섞였어요/모르겠어요"로 넘긴다
    sure: bool = False    # 앞 구간과 다르다고 물었는데 맞다고 했다
    undo: bool = False    # 방금 누른 것을 취소한다
    more: str = ""        # "이 사람 더 등록하기"로 듣는 중인 사람


@app.post("/api/recordings/{rec_id}/voices/clip")
def voice_clip(rec_id: str, body: VoiceClip, request: Request):
    """들려준 구간을 한 사람의 목소리로 저장하거나 넘긴다. 앞서 저장한 것과 많이 다르면 저장하지 않고 {"ask": 까닭}"""
    _only_this_mac(request, VOICE_LOCAL)
    entry = _must_meta(rec_id)
    clip = next((c for c in _voice_clips.get(rec_id) or [] if c["start"] == body.start and c["end"] == body.end), None)
    if clip is None:
        raise HTTPException(409, "목소리 등록을 다시 열어 주세요")
    span = [clip["start"], clip["end"]]
    if body.undo:
        def f(d):
            d["people"] = {n: [c for c in cs if c["rec"] != rec_id or [c["start"], c["end"]] != span] for n, cs in d["people"].items()}
            d["skip"][rec_id] = [s for s in d["skip"].get(rec_id) or [] if s != span]
        VOICES.change(f)
    elif body.name:
        name = _voice_name(body.name)
        why = None if body.sure else VOICES.doubt(name, clip["vec"])
        if why:
            return {"ask": why}
        VOICES.add(rec_id, entry["created_at"], clip, name)
    else:
        VOICES.change(lambda d: d["skip"].setdefault(rec_id, []).append(span))
    return _voice_screen(rec_id, body.more)


class VoiceMatch(BaseModel):
    people: list[str] = []   # 이 회의에 온 사람. 비우면 등록한 모두
    little: list[str] = []   # 20초를 못 채웠지만 넣을 사람 (그 사람의 줄은 모두 "확인 필요")
    rev: str = ""
    dry: bool = True         # 바꾸지 않고 세기만


@app.post("/api/recordings/{rec_id}/voices/match")
def voice_match(rec_id: str, body: VoiceMatch, request: Request, background_tasks: BackgroundTasks):
    """이미 만든 글의 화자를 등록한 목소리로 다시 정한다. 직접 정한 줄과 직접 고친 글은 그대로 둔다. 바꾸기 전 상태는 되돌리기에 쌓는다"""
    _, result, path = _voice_ready(rec_id, request)
    people = VOICES.ready(body.people, body.little)
    if not people:
        raise HTTPException(409, f"목소리를 {voices.ENROLL_SEC:.0f}초 넘게 등록한 사람이 {voices.MIN_PEOPLE}명은 있어야 해요")
    spans = [[w["start"], w["end"]] for w in result["words"]]
    wins, embs = _ask_voices("match", rec_id, path, spans, voices.WIN, voices.HOP, join=True)
    with _edit_lock:
        entry, result, json_path = _load_result(rec_id)
        _check_rev(result, body.rev)
        if [[w["start"], w["end"]] for w in result["words"]] != spans:
            raise HTTPException(409, "그 사이 대화가 바뀌었어요. 화면을 새로 고친 뒤 다시 해 주세요")
        old, cache = {**result}, {(ln.get("lang"), ln["text"]): ln["tr"] for ln in result["lines"] if ln.get("tr")}
        fields, count = voices.apply(entry, result, result, people, wins, embs, body.little)
        if body.dry:
            return count
        live_translations(rec_id, result["lines"])
        speakers.absorb_removed(result)
        fix_terms(result)
        glossary_fix.carry_edits(old, result)
        left = translate_foreign(result, cache, local_only=True)
        _save_result(rec_id, result, json_path, "등록한 목소리로 맞추기", **fields, voice_people=body.people or None,
                     **({"status": "summarizing", "translating": True} if left else {}))
    if left:
        background_tasks.add_task(translate_new_lines, rec_id)
    return {**get_recording(rec_id), "count": count}


def translate_new_lines(rec_id: str) -> None:
    job = start_job(rec_id)
    try:
        with power.ollama():
            fill_translation(rec_id, job)
    finally:
        end_job(rec_id, job)
        patch_meta(rec_id, status="done")


def _load_result(rec_id: str) -> tuple[dict, dict, Path]:
    entry = get_meta(rec_id)
    if entry is None:
        raise HTTPException(404, "not found")
    if entry.get("status") != "done":
        raise HTTPException(409, "처리가 끝난 녹음만 바꿀 수 있어요")
    json_path = TRANSCRIPTS_DIR / f"{rec_id}.json"
    if not json_path.exists():
        raise HTTPException(409, "줄 정보가 없는 예전 기록이에요. 다시 처리하면 바꿀 수 있어요")
    return entry, json.loads(json_path.read_text(encoding="utf-8")), json_path


def _speaker_name(name: str) -> str:
    name = " ".join(name.split())[:30]
    if any(c in name for c in "[]"):
        raise HTTPException(400, "이름에 [ ] 는 쓸 수 없어요")
    return name


def _speaker_fields(entry: dict, result: dict, names: dict, forget: str | None = None) -> dict:
    """줄 화자나 이름을 바꾼 뒤 meta에 쓸 값. forget: 바꾸거나 지운 이름 (기준 구간도 버린다)"""
    anchors = speakers.name_anchors(entry, result["lines"])
    anchors.pop(forget, None)
    live = {str(ln["speaker"]) for ln in result["lines"]}
    names = {k: v for k, v in names.items() if k in live}
    gone = set((entry.get("speaker_names") or {}).values()) - set(names.values())  # 줄이 하나도 안 남은 사람
    anchors = speakers.refresh_anchors(names, {k: v for k, v in anchors.items() if k not in gone}, result["lines"])
    return {"speaker_names": names or None, "speaker_anchors": anchors or None,
            "names_dropped": [n for n in anchors if n not in names.values()] or None}


@app.get("/api/recordings/{rec_id}/speakers")
def speaker_overview(rec_id: str):
    """화자 정리 칸: 화자마다 말한 시간과 대표 발언, 이름 추천(내용 칸의 참석자, 다른 녹음에 쓴 이름. 저절로 붙이지 않는다)"""
    entry, result, _ = _load_result(rec_id)
    names = entry.get("speaker_names") or {}
    used = [n for m in read_meta() if not m.get("deleted_at") and m["id"] != rec_id for n in (m.get("speaker_names") or {}).values()]
    tips = [*speakers.attendees(entry.get("note") or ""), *(entry.get("names_dropped") or []), *used]
    return {"rev": speakers.rev(result.get("lines") or []), "speakers": speakers.overview(result, names), "suggest": list(dict.fromkeys(tips))[:20]}


@app.post("/api/recordings/{rec_id}/speaker-name")
def set_speaker_name(rec_id: str, speaker: int = Form(...), name: str = Form(""), merge: bool = Form(False)):
    """화자 번호에 이름을 붙인다 (빈 이름이면 지움). 녹음별로 meta.speaker_names에 저장하고 전사 글에도 반영한다.
    다른 화자가 이미 쓰는 이름이면 merge일 때만 그 화자로 합친다"""
    name = _speaker_name(name)
    with _edit_lock:
        entry, result, json_path = _load_result(rec_id)
        idx = [i for i, ln in enumerate(result.get("lines") or []) if ln["speaker"] == speaker]
        if not idx:
            raise HTTPException(404, "그런 화자가 없어요. 화면을 새로 고쳐 주세요")
        names = dict(entry.get("speaker_names") or {})
        old = names.pop(str(speaker), None)
        same = next((int(k) for k, v in names.items() if v == name), None) if name else None
        if same is not None:
            if not merge:
                raise HTTPException(409, f"'{name}'은(는) 이미 다른 화자 이름이에요. 같은 사람이면 합쳐 주세요")
            speakers.assign(result, idx, same)
        elif name:
            names[str(speaker)] = name
        _save_result(rec_id, result, json_path, f"'{name}'(으)로 합치기" if same is not None else "이름 바꾸기",
                     **_speaker_fields(entry, result, names, old if old != name else None))
    return get_recording(rec_id)


class LineSpeakers(BaseModel):
    lines: list[int]
    speaker: int          # 0이면 새 화자
    name: str = ""        # 새 화자의 이름
    rev: str = ""         # 화면이 보던 줄의 지문 (lines_rev)


class LineAt(BaseModel):
    at: int = 0           # 줄 글에서 나눌 자리 (글자 수)
    rev: str = ""
    speaker: int = -1     # 나눈 뒷줄의 화자 (0이면 새 화자, -1이면 그대로)
    name: str = ""        # 새 화자의 이름
    dry: bool = False     # 저장하지 않고 나뉠 시각만 (그 자리를 들어 보게)


def _check_rev(result: dict, rev: str) -> None:
    if rev and rev != speakers.rev(result["lines"]):
        raise HTTPException(409, "그 사이 대화가 바뀌었어요. 화면을 새로 고친 뒤 다시 해 주세요")


@app.post("/api/recordings/{rec_id}/lines/speaker")
def set_lines_speaker(rec_id: str, body: LineSpeakers):
    """고른 줄의 화자를 한 번에 바꾼다. 직접 정한 화자는 화자 수를 바꾸거나 다시 처리해도 시각으로 찾아 다시 입힌다"""
    with _edit_lock:
        entry, result, json_path = _load_result(rec_id)
        _check_rev(result, body.rev)
        idx = sorted(set(body.lines))
        if not idx or idx[0] < 0 or idx[-1] >= len(result.get("lines") or []):
            raise HTTPException(404, "그런 줄이 없어요")
        names = _assign(entry, result, idx, body.speaker, body.name)
        _save_result(rec_id, result, json_path, f"{len(idx)}줄 화자 바꾸기", **_speaker_fields(entry, result, names))
    return get_recording(rec_id)


class LineRemove(BaseModel):
    lines: list[int] = []
    speaker: int = 0      # 0보다 크면 이 화자의 줄을 모두
    rev: str = ""


@app.post("/api/recordings/{rec_id}/lines/remove")
def remove_lines(rec_id: str, body: LineRemove):
    """대화를 지운다: 글과 낱말이 빠지고 그 시간은 앞 줄에 이어 붙는다. 소리와 이미 만든 요약은 그대로다"""
    with _edit_lock:
        entry, result, json_path = _load_result(rec_id)
        _check_rev(result, body.rev)
        lines = result.get("lines") or []
        idx = [i for i, ln in enumerate(lines) if ln["speaker"] == body.speaker] if body.speaker > 0 else sorted(set(body.lines))
        if not idx or idx[0] < 0 or idx[-1] >= len(lines):
            raise HTTPException(404, "그런 대화가 없어요")
        try:
            words = speakers.remove(result, idx)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        left = sum(ln.get("lang") not in (None, "ko") and not ln.get("tr") for ln in result["lines"])
        _save_result(rec_id, result, json_path, "화자의 대화 지우기" if body.speaker > 0 else "대화 지우기", words,
                     **_speaker_fields(entry, result, entry.get("speaker_names") or {}), tr_failed=left or None)
    return get_recording(rec_id)


def _assign(entry: dict, result: dict, idx: list[int], speaker: int, name: str) -> dict:
    """줄의 화자를 바꾸고 (0이면 name으로 새 화자) 이름표를 돌려준다"""
    names, name = dict(entry.get("speaker_names") or {}), _speaker_name(name)
    if speaker > 0 and speaker not in {ln["speaker"] for ln in result["lines"]}:
        raise HTTPException(404, "그런 화자가 없어요")
    if speaker <= 0 and name and name in names.values():
        raise HTTPException(409, f"'{name}'은(는) 이미 있는 화자예요. 목록에서 골라 주세요")
    n = speakers.assign(result, idx, speaker)
    if speaker <= 0 and name:
        names[str(n)] = name
    return names


@app.post("/api/recordings/{rec_id}/lines/{idx}/speaker")
def set_line_speaker(rec_id: str, idx: int, speaker: int = Form(...)):
    """줄 하나의 화자를 바꾼다 (speaker 0이면 새 화자)"""
    return set_lines_speaker(rec_id, LineSpeakers(lines=[idx], speaker=speaker))


@app.post("/api/recordings/{rec_id}/lines/{idx}/split")
def split_line(rec_id: str, idx: int, body: LineAt, background_tasks: BackgroundTasks):
    """두 사람 말이 섞인 줄을 글의 한 자리에서 둘로 나눈다. approx: 고친 글이라 시각을 어림했다"""
    with _edit_lock:
        entry, result, json_path = _line_result(rec_id, idx)
        _check_rev(result, body.rev)
        try:
            sure = speakers.split(result, idx, body.at)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if body.dry:
            return {"start": result["lines"][idx + 1]["start"], "approx": not sure}
        if body.speaker >= 0:
            entry = {**entry, "speaker_names": _assign(entry, result, [idx + 1], body.speaker, body.name)}
        left = _save_lines(rec_id, entry, result, json_path, "줄 나누기")
    if left:
        background_tasks.add_task(translate_new_lines, rec_id)
    return {**get_recording(rec_id), "approx": not sure}


@app.post("/api/recordings/{rec_id}/lines/{idx}/merge")
def merge_line(rec_id: str, idx: int, body: LineAt, background_tasks: BackgroundTasks):
    """줄을 바로 아래 줄과 합친다 (화자는 윗줄 화자)"""
    with _edit_lock:
        entry, result, json_path = _line_result(rec_id, idx)
        _check_rev(result, body.rev)
        if idx + 1 >= len(result["lines"]):
            raise HTTPException(404, "아래에 줄이 없어요")
        try:
            speakers.merge(result, idx)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        left = _save_lines(rec_id, entry, result, json_path, "줄 합치기")
    if left:
        background_tasks.add_task(translate_new_lines, rec_id)
    return get_recording(rec_id)


def _save_lines(rec_id: str, entry: dict, result: dict, json_path: Path, label: str) -> int:
    """나누거나 합친 줄을 저장한다. 번역을 다시 해야 할 외국어 줄 수를 돌려준다 (있으면 처리 중으로 바꿔 둔다)"""
    left = translate_foreign(result, local_only=True)
    _save_result(rec_id, result, json_path, label, **_speaker_fields(entry, result, entry.get("speaker_names") or {}),
                 **({"status": "summarizing", "translating": True} if left else {}))
    return left


# ---------- 바로 전 상태로 ----------
# 대화를 바꿀 때마다 바꾸기 전 줄과 화자 정보를 {id}.undo.json에 쌓는다 (최근 10개). 목소리 묶음은 바뀌지 않아 넣지 않고, 낱말은 줄을 지울 때 뺀 것만 words에 넣는다
UNDO_MAX = 10
UNDO_RESULT = ("lines", "text", "speakers", "glossary_fix", "line_original", "removed")
UNDO_META = ("speakers", "num_speakers", "speaker_names", "speaker_anchors", "names_dropped", "pins_lost", "voice_match")


def _undo_path(rec_id: str) -> Path:
    return TRANSCRIPTS_DIR / f"{rec_id}.undo.json"


def clear_undo(rec_id: str, entry: dict) -> None:
    _undo_path(rec_id).unlink(missing_ok=True)
    entry.pop("undo", None)


@app.post("/api/recordings/{rec_id}/undo")
def undo_change(rec_id: str):
    """대화에서 마지막으로 바꾼 것(화자, 이름, 줄 나누기·합치기, 글 고치기) 하나를 되돌린다. 용어집에 기억한 것은 그대로다"""
    with _edit_lock:
        _, result, json_path = _load_result(rec_id)
        path = _undo_path(rec_id)
        stack = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not stack:
            raise HTTPException(409, "되돌릴 것이 없어요")
        last = stack.pop()
        for k in UNDO_RESULT:
            result.pop(k, None)
        result.update(last["result"])
        for k, w in last.get("words") or []:  # 지운 줄의 낱말을 제자리에
            result["words"].insert(k, w)
        _write_result(rec_id, result, json_path, last["meta"].get("speaker_names") or {})
        path.write_text(json.dumps(stack, ensure_ascii=False), encoding="utf-8")
        patch_meta(rec_id, **{k: last["meta"].get(k) for k in UNDO_META}, undo=stack[-1]["label"] if stack else None,
                   tr_failed=untranslated(rec_id) or None)
    return {**get_recording(rec_id), "undone": last["label"]}


# ---------- 소리 듣기 ----------
AUDIO_MAX_SEC = 900
AUDIO_PART = 1 << 20


def _only_this_mac(request: Request, what: str = here("소리는 이 노트북에서 localhost 주소로 열었을 때만 들을 수 있어요")) -> None:
    """음성 삭제·설정·게시는 이 Mac의 브라우저에서만. 외부 주소로 로그인한 기기에도 열지 않는다"""
    if not auth.is_local(request.scope) or request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, what)


@app.get("/api/recordings/{rec_id}/audio")
def get_audio(rec_id: str, request: Request, start: float = 0, end: float = 0, whole: bool = False):
    """녹음의 start~end초만 작은 wav로 준다. 파일은 그 구간만 읽는다. 브라우저가 조각(Range)으로 달라고 하면 조각만 준다.
    로그인한 기기에서도 들을 수 있다 (로그인은 auth.Gate가 본다). whole: 휴대폰 앱이 녹음 전체를 1MB까지의 조각(Range)으로만 읽는다"""
    import struct
    import wave
    from fastapi.responses import Response
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, "다른 사이트에서는 들을 수 없어요")
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("range", ""))
    if whole and not (m and m[1] and m[2] and 0 <= int(m[2]) - int(m[1]) < AUDIO_PART):
        raise HTTPException(400, "전체 소리는 조각(Range)으로만 줄 수 있어요")
    if SESSIONS:
        raise HTTPException(409, "녹음 중에는 소리를 틀 수 없어요 (마이크로 다시 들어가요)")
    if not re.fullmatch(r"[0-9A-Za-z_]+", rec_id):
        raise HTTPException(404, "not found")
    _must_meta(rec_id)
    path = find_audio_path(rec_id)
    if path is None or path.suffix != ".wav":
        raise HTTPException(404, "들을 수 있는 소리 파일이 없어요")
    try:
        with wave.open(str(path), "rb") as w:
            rate, size, ch, total = w.getframerate(), w.getsampwidth(), w.getnchannels(), w.getnframes()
            first = max(0, min(total, int(start * rate)))
            last = max(first, min(total, int((end if end > start else start + 10) * rate), first + AUDIO_MAX_SEC * rate))
            if whole:
                first, last = 0, total
            step, data = size * ch, (last - first) * size * ch
            head = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data, b"WAVE", b"fmt ", 16, 1, ch, rate, rate * step, step, size * 8, b"data", data)
            a, b, part = 0, len(head) + data - 1, False
            if m and (m[1] or m[2]):
                part, full = True, b + 1
                a, b = (int(m[1]), min(b, int(m[2])) if m[2] else b) if m[1] else (max(0, full - int(m[2])), b)
                if a > b:
                    return Response(status_code=416, headers={"Content-Range": f"bytes */{full}"})
            body = head[a:b + 1]
            x, y = max(0, a - len(head)), b + 1 - len(head)  # 소리 부분에서 줄 자리
            if y > x:
                w.setpos(first + x // step)
                body += w.readframes(-(-y // step) - x // step)[x % step:][:y - x]
    except wave.Error as e:
        raise HTTPException(409, "소리 파일을 읽지 못했어요") from e
    return Response(body, status_code=206 if part else 200, media_type="audio/wav", headers={
        "Accept-Ranges": "bytes", "Cache-Control": "no-store",
        **({"Content-Range": f"bytes {a}-{b}/{len(head) + data}"} if part else {})})


@app.delete("/api/recordings/{rec_id}/audio")
def delete_audio(rec_id: str, request: Request, dry: bool = False):
    """소리만 지운다: 녹음과 올린 원본(파생 파일 포함). 글·요약·이름은 남고, 되살릴 수 없다. dry: 지우지 않고 줄어들 크기만 센다"""
    _only_this_mac(request, here("음성 삭제는 이 노트북에서 localhost 주소로 열었을 때만 할 수 있어요"))
    if not re.fullmatch(r"[0-9A-Za-z_]+", rec_id):
        raise HTTPException(404, "not found")
    with _edit_lock, _meta_lock:
        entry = _must_meta(rec_id)
        if _busy(entry) or entry.get("lang_check"):
            raise HTTPException(409, "녹음하거나 처리하는 중이라 지울 수 없어요. 끝난 뒤에 지워 주세요.")
        if entry.get("status") != "done" or not (TRANSCRIPTS_DIR / f"{rec_id}.json").exists():
            raise HTTPException(409, "아직 텍스트로 만들지 않은 녹음이에요. 텍스트를 만든 뒤에 지울 수 있어요.")
        files = [p for d in (RECORDINGS_DIR, ORIGINALS_DIR) for p in d.glob(f"{rec_id}.*")]
        if not files:
            raise HTTPException(404, "지울 음성 파일이 없어요")
        size = sum(p.stat().st_size for p in files)
        if not dry:
            for p in files:
                p.unlink(missing_ok=True)
            patch_meta(rec_id, audio_deleted=utc_now("seconds"), lang_hint=None)
    return {"id": rec_id, "bytes": size, "files": len(files)}


@app.post("/api/recordings/{rec_id}/termfix")
def fix_term(rec_id: str, line: int = Form(...), src: str = Form(...), dst: str = Form(...), action: str = Form(...)):
    """대화 줄의 용어 바꾸기를 화면에서 고친다. revert: 바꾼 용어를 원래 표기로 되돌리고 앞으로 바꾸지 않음으로 기억,
    apply: 제안대로 바꾸기, ignore: 제안을 지우고 앞으로 제안하지 않음. 요약은 그대로다 ("요약 다시 만들기"로 반영)"""
    if action not in ("revert", "apply", "ignore"):
        raise HTTPException(400, "bad action")
    with _edit_lock:
        _, result, json_path = _line_result(rec_id, line)
        if not glossary_fix.relabel(result, line, src, dst, action):
            raise HTTPException(409, "이미 바뀌었거나 없는 바꾸기예요. 화면을 새로 고쳐 주세요")
        _save_result(rec_id, result, json_path, "용어 바꾸기")
    if action in ("revert", "ignore"):
        try:
            GLOSSARY.set_keep(dst, src, True)
        except KeyError:
            pass  # 그 사이 용어집에서 지운 용어: 기억할 곳이 없다
    return get_recording(rec_id)


# ---------- 끝난 녹음 고치기: 용어집으로 훑기, 줄 글, 요약 글 ----------
_edit_lock = threading.Lock()  # 결과 json을 읽고-고치고-쓰는 동안


class TermPicks(BaseModel):
    picks: list[tuple[int, str, str]]  # (줄 번호, 원래 표기, 용어)


class LineEdit(BaseModel):
    text: str
    before: str                        # 화면이 보던 글 (그 사이 바뀌었으면 저장하지 않는다)
    tr: str | None = None
    learn: list[tuple[str, str]] = []  # "앞으로도 이렇게 고치기": (잘못 들은 말, 바른 말)


class SummaryEdit(BaseModel):
    doc: dict                          # {title, lead, sections} (server/sumdoc.py)
    rev: str                           # 화면이 보던 요약의 지문 (그 사이 바뀌었으면 저장하지 않는다)
    label: str = "고치기"               # 되돌리기에 보일 이름


def _write_result(rec_id: str, result: dict, json_path: Path, names: dict) -> None:
    """고친 결과를 .json과 .txt에 함께 쓴다"""
    keep_summary_sig(rec_id)
    tmp = json_path.with_suffix(".json.tmp")  # 쓰는 도중 멈춰도 결과가 깨지지 않게
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(json_path)
    (TRANSCRIPTS_DIR / f"{rec_id}.txt").write_text(format_transcript(result, names), encoding="utf-8")


def _save_result(rec_id: str, result: dict, json_path: Path, label: str, words: list | None = None, **meta) -> None:
    """바꾼 대화와 meta 값을 저장한다. 바꾸기 전 상태는 되돌리기 기록에 쌓는다. label: 되돌리기에 보일 이름. words: 뺀 낱말 [[자리, 낱말]]"""
    before, entry, path = json.loads(json_path.read_text(encoding="utf-8")), _must_meta(rec_id), _undo_path(rec_id)
    stack = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    stack.append({"label": label, "result": {k: before[k] for k in UNDO_RESULT if k in before},
                  "meta": {k: entry.get(k) for k in UNDO_META}, **({"words": words} if words else {})})
    path.write_text(json.dumps(stack[-UNDO_MAX:], ensure_ascii=False), encoding="utf-8")
    _write_result(rec_id, result, json_path, (meta if "speaker_names" in meta else entry).get("speaker_names") or {})
    patch_meta(rec_id, **keep_numbers(entry, before), speakers=result.get("speakers"), undo=label, **meta)


def keep_numbers(entry: dict, before: dict) -> dict:
    """요약이 있는데 대화를 처음 바꾸면 그때의 화자 번호를 남긴다 (요약 글의 "화자 N"을 나중에도 찾게)"""
    if entry.get("summary_spk") or not (SUMMARIES_DIR / f"{entry['id']}.txt").exists():
        return {}
    return {"summary_spk": speakers.number_spans(before.get("lines") or [])}


def _line_result(rec_id: str, idx: int) -> tuple[dict, dict, Path]:
    entry, result, json_path = _load_result(rec_id)
    if not 0 <= idx < len(result.get("lines") or []):
        raise HTTPException(404, "그런 줄이 없어요")
    return entry, result, json_path


@app.get("/api/recordings/{rec_id}/termcheck")
def term_check(rec_id: str):
    """지금 용어집으로 바꿀 곳 미리 보기 (아무것도 저장하지 않는다)"""
    _, result, _ = _load_result(rec_id)
    lines = result.get("lines") or []
    return {"items": [{**r, "start": lines[r["line"]]["start"]} for r in glossary_fix.review(result, GLOSSARY.load()["terms"])]}


@app.post("/api/recordings/{rec_id}/termcheck")
def term_check_apply(rec_id: str, body: TermPicks):
    """미리 보기에서 고른 것만 바꾼다. 요약은 그대로다"""
    with _edit_lock:
        _, result, json_path = _load_result(rec_id)
        n = glossary_fix.apply_picks(result, set(body.picks), GLOSSARY.load()["terms"])
        if not n:
            raise HTTPException(409, "바꿀 곳이 없어요. 글이나 용어집이 그 사이 바뀌었으면 다시 찾아 주세요")
        _save_result(rec_id, result, json_path, f"용어 {n}곳 바꾸기")
    return {**get_recording(rec_id), "changed": n}


@app.put("/api/recordings/{rec_id}/lines/{idx}/text")
def edit_line_text(rec_id: str, idx: int, body: LineEdit):
    """줄 글을 직접 고친다. 처음 글은 남겨 두어 되돌릴 수 있다. learn이 있으면 용어집에 기억한다"""
    text = " ".join(body.text.split())
    tr_text = None if body.tr is None else " ".join(body.tr.split())
    if not text:
        raise HTTPException(400, "빈 글로는 저장할 수 없어요")
    if len(text) > 20000 or len(tr_text or "") > 20000:
        raise HTTPException(400, "글이 너무 길어요")
    with _edit_lock:
        _, result, json_path = _line_result(rec_id, idx)
        if result["lines"][idx]["text"] != body.before:
            raise HTTPException(409, "그 사이 이 줄이 바뀌었어요. 고친 글을 복사해 두고 새로 고친 뒤 다시 고쳐 주세요")
        glossary_fix.edit_line(result, idx, text, tr_text)
        _save_result(rec_id, result, json_path, "글 고치기")
    learned = []
    for form, term in body.learn[:10]:
        if form in body.before and term in text:
            try:
                learned.append({"from": form, "to": term, "mode": GLOSSARY.learn(form, term)})
            except ValueError:
                pass
    return {**get_recording(rec_id), "learned": learned}


@app.delete("/api/recordings/{rec_id}/lines/{idx}/text")
def unedit_line_text(rec_id: str, idx: int):
    """직접 고친 줄을 처음 글로 되돌린다 (용어집에 기억한 것은 그대로)"""
    with _edit_lock:
        _, result, json_path = _line_result(rec_id, idx)
        if not glossary_fix.unedit_line(result, idx):
            raise HTTPException(409, "직접 고친 줄이 아니에요")
        _save_result(rec_id, result, json_path, "처음 글로 되돌리기")
    return get_recording(rec_id)


# ---------- 이상한 부분 표시 ----------
_speech_lock = threading.Lock()


def speech_spans(rec_id: str, result: dict) -> list | None:
    """말소리 구간. 예전 녹음은 결과에 없어서 처음 한 번 워커가 재고(CPU만, 81분에 10초쯤) 옆 파일에 둔다 (결과 파일은 안 바꾼다).
    보기만 하는 화면이라 워커를 켜지는 않는다. 꺼져 있으면 재지 않고 넘어가고, 다음에 켜져 있을 때 잰다"""
    if result.get("speech") is not None:
        return result["speech"]
    path = TRANSCRIPTS_DIR / f"{rec_id}.speech.json"
    with _speech_lock:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        audio = find_audio_path(rec_id)
        if audio is None or SESSIONS:  # 녹음 중에는 재지 않는다
            return None
        try:
            with power.use(wake=False):
                r = requests.post(f"{WORKER_URL}/speech", timeout=(5, 180), data={"path": str(audio.relative_to(DATA_DIR))})
            r.raise_for_status()
            spans = r.json()["speech"]
        except requests.ConnectionError:
            return None
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"[voice-notes] {rec_id} 말소리 구간을 재지 못함: {e}")
            return None
        path.write_text(json.dumps(spans), encoding="utf-8")
        return spans


@app.get("/api/recordings/{rec_id}/suspects")
def get_suspects(rec_id: str):
    """잘못 받아썼을 수 있는 곳 (심한 것부터). top: 처음에 보여 줄 수"""
    entry, result, _ = _load_result(rec_id)
    items = suspect.find(result, GLOSSARY.load()["terms"], speech_spans(rec_id, result))
    return {"items": items, "rev": speakers.rev(result.get("lines") or []), "top": max(10, round((entry.get("duration") or 0) / 120))}


@app.post("/api/recordings/{rec_id}/suspects/ok")
def suspect_ok(rec_id: str, key: str = Form(...)):
    """"괜찮음": 이 표시는 다시 보이지 않게 한다"""
    with _edit_lock:
        _, result, json_path = _load_result(rec_id)
        ok = result.setdefault("suspect_ok", [])
        if key[:300] not in ok:
            ok.append(key[:300])
            json_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True}


def _summary_slot(rec_id: str, kind: str) -> tuple[dict, dict]:
    if _must_meta(rec_id).get("status") != "done":
        raise HTTPException(409, "처리하는 중에는 요약을 고칠 수 없어요")
    slots = read_summaries(rec_id)
    if not slots.get(kind):
        raise HTTPException(404, "아직 만들지 않은 요약이에요")
    return slots, slots[kind]


def _push_undo(slot: dict, label: str) -> None:
    slot["undo"] = [*(slot.get("undo") or []), {"label": label, "doc": slot["doc"], "edited": bool(slot.get("edited"))}][-sumdoc.UNDO_MAX:]


@app.put("/api/recordings/{rec_id}/summary/{kind}")
def edit_summary(rec_id: str, kind: str, body: SummaryEdit):
    """요약을 직접 고친다 (문서를 통째로 보낸다). 복사·내보내기에 고친 글이 나간다. 처음 만든 요약과 고치기 전 상태는 남겨 둔다"""
    with _edit_lock:
        slots, slot = _summary_slot(rec_id, kind)
        lines, was = _lines_of(rec_id), slot["doc"]
        if body.rev != sumdoc.rev(now_doc(was, lines)):
            raise HTTPException(409, "그 사이 요약이 바뀌었어요. 화면을 새로 고친 뒤 다시 고쳐 주세요")
        doc = sumdoc.clean_doc(body.doc)
        if not any(s["items"] for s in doc["sections"]):
            raise HTTPException(400, "요약이 비었어요. 항목을 하나는 남겨 주세요")
        _push_undo(slot, " ".join(body.label.split())[:40])
        if not slot.get("edited"):
            slot["first"] = was
        # 화면이 보낸 글의 "화자 N"은 지금 번호다
        slot.update(edited=True, doc={**doc, **{k: was[k] for k in ("info", "sig", "from") if was.get(k)}, "spk": speakers.number_spans(lines)})
        write_summaries(rec_id, slots)
    return get_recording(rec_id)


@app.post("/api/recordings/{rec_id}/summary/{kind}/{action}")
def summary_action(rec_id: str, kind: str, action: str):
    """undo: 바로 전으로 / first: 처음 만든 요약으로 / kept: 다시 만들기 전에 직접 고쳤던 요약과 맞바꾸기 /
    asis: 상세를 고쳤지만 간략은 그대로 두기 (다시 묻지 않는다)"""
    with _edit_lock:
        slots, slot = _summary_slot(rec_id, kind)
        if action == "undo" and slot.get("undo"):
            last = slot["undo"].pop()
            slot.update(doc=last["doc"], edited=last["edited"])
        elif action == "first" and slot.get("edited") and slot.get("first"):
            _push_undo(slot, "처음 요약으로")
            slot.update(doc=slot["first"], edited=False)
        elif action == "kept" and slot.get("kept"):
            slots[kind] = {**slot["kept"], "kept": {k: slot[k] for k in ("doc", "edited", "first") if k in slot}}
        elif action == "asis" and kind == "brief" and slots["detail"]:
            slot["asked"] = sumdoc.rev(slots["detail"]["doc"])
        else:
            raise HTTPException(409, "되돌릴 것이 없어요")
        write_summaries(rec_id, slots)
    return get_recording(rec_id)


@app.get("/api/recordings/{rec_id}/summary/{kind}")
def get_summary_text(rec_id: str, kind: str, fmt: str = "plain"):
    """간략(brief)이나 상세(detail) 요약을 밖에 붙일 글로. fmt: plain(서식 없는 글) | md"""
    text = summary_text(rec_id, kind, fmt)
    if not text:
        raise HTTPException(404, "아직 만들지 않은 요약이에요")
    return {"kind": kind, "name": sumdoc.NAMES[kind], "fmt": fmt, "text": text}


# ---------- 게시: 요약 하나를 .env에 정해 둔 곳으로 보낸다 (보내는 방법은 server/publish.py) ----------
PUBLISH_LOCAL = here("게시는 이 노트북에서 localhost 주소로 열었을 때만 할 수 있어요")
_publishing: set[str] = set()  # 보내는 중인 녹음


class PublishPick(BaseModel):
    kind: str
    rev: str       # 미리 본 글의 지문. 그 사이 글이 바뀌었거나 이미 보냈으면 보내지 않는다
    tz: int = -540


def publish_payload(entry: dict, kind: str, doc: dict, tz: int = -540) -> dict:
    """보낼 JSON. 음성과 대화 전문은 넣지 않는다. doc의 화자 번호는 지금 번호"""
    doc = named(doc, entry.get("speaker_names") or {})
    title = entry.get("title") or doc.get("title") or ""
    plain = lambda t: re.sub(r"\*\*(.+?)\*\*", r"\1", t or "")
    items = {t: [it for s in doc["sections"] if s["type"] == t for it in s["items"]] for t in ("decisions", "todos")}
    local = timezone(-timedelta(minutes=max(-840, min(840, tz))))
    return {"title": title, "date": parse_utc(entry["created_at"]).astimezone(local).isoformat(timespec="minutes"),
            "kind": kind, "kind_name": sumdoc.NAMES[kind], "text": sumdoc.to_plain(doc, title), "markdown": sumdoc.to_md(doc, title),
            "decisions": [plain(it["text"]) for it in items["decisions"]],
            "todos": [{"text": plain(it["text"]), "who": it.get("who") or "", "due": it.get("due") or ""} for it in items["todos"]],
            "recording_id": entry["id"]}


def publish_sha(payload: dict) -> str:
    """보낸 글의 지문 (보낸 뒤 요약을 고쳤는지 알아본다)"""
    return hashlib.sha1(json.dumps([payload[k] for k in ("title", "text", "markdown")], ensure_ascii=False).encode()).hexdigest()[:16]


def _publish_view(rec_id: str, kind: str, tz: int) -> tuple[dict, str]:
    """(보낼 JSON, 화면이 본 것과 같은지 견줄 지문)"""
    entry = _must_meta(rec_id)
    doc = now_doc(_summary_slot(rec_id, kind)[1]["doc"], _lines_of(rec_id))
    payload, sent = publish_payload(entry, kind, doc, tz), (entry.get("published") or {}).get(kind)
    return payload, hashlib.sha1(json.dumps([payload, sent, publish.target()], ensure_ascii=False).encode()).hexdigest()[:16]


@app.get("/api/recordings/{rec_id}/publish")
def preview_publish(rec_id: str, request: Request, tz: int = -540):
    """게시 미리 보기: 받는 곳 이름(정하지 않았으면 null)과 실제로 나갈 JSON. 아무것도 보내지 않는다"""
    _only_this_mac(request, PUBLISH_LOCAL)
    out = {}
    for kind in (k for k, slot in read_summaries(rec_id).items() if slot):
        payload, rev = _publish_view(rec_id, kind, tz)
        out[kind] = {"payload": payload, "rev": rev}
    return {"to": publish.target(), "kinds": out}


@app.post("/api/recordings/{rec_id}/publish")
def publish_summary(rec_id: str, body: PublishPick, request: Request):
    """미리 본 글을 그대로 한 번 보낸다. 실패해도 다시 보내지 않는다"""
    _only_this_mac(request, PUBLISH_LOCAL)
    to = publish.target()
    if not to:
        raise HTTPException(409, "보낼 곳이 아직 없어요")
    with _edit_lock:
        if rec_id in _publishing:
            raise HTTPException(409, "지금 보내는 중이에요")
        payload, rev = _publish_view(rec_id, body.kind, body.tz)
        if rev != body.rev:
            raise HTTPException(409, "미리 본 뒤에 글이 바뀌었거나 이미 보냈어요. [공유]를 다시 열어 확인해 주세요")
        _publishing.add(rec_id)
        was = (_must_meta(rec_id).get("published") or {}).get(body.kind)

    def record(value):
        with _meta_lock:
            patch_meta(rec_id, published={**(_must_meta(rec_id).get("published") or {}), body.kind: value})
    sent = {"at": utc_now("seconds"), "to": to, "sha": publish_sha(payload)}
    try:
        record({**sent, "unknown": True})  # 보내는 중에 서버가 멈춰도 "확인해 주세요"가 남게 먼저 적는다
        try:
            publish.send(payload)
            record(sent)
            error = None
        except publish.PublishError as e:
            print(f"[voice-notes] {rec_id} 게시 실패: {e}")
            error = {"message": str(e), "unknown": e.unknown}
            if not e.unknown:
                record(was)
    finally:
        _publishing.discard(rec_id)
    return {**get_recording(rec_id), "publish_error": error}


def _fmt_ts(sec: float) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


@app.get("/api/recordings/{rec_id}/export")
def export_recording(rec_id: str, fmt: str = "md", tz: int = 0):
    """내보내기. md: 제목(날짜)·간략 요약·상세 요약·대화(이름, 시각) / txt: 대화만. 휴대폰에서도 내려받게 첨부 파일로 보낸다"""
    from urllib.parse import quote
    from fastapi.responses import Response
    data = get_recording(rec_id)
    names = data.get("speaker_names") or {}
    json_path = TRANSCRIPTS_DIR / f"{rec_id}.json"
    lines = (json.loads(json_path.read_text(encoding="utf-8")).get("lines") or []) if json_path.exists() else []
    # tz: 브라우저 Date.getTimezoneOffset() (분, 한국은 -540). 제목·파일 이름을 받는 사람의 현지 시각으로
    local = parse_utc(data["created_at"]) - timedelta(minutes=max(-840, min(840, tz)))
    when = local.strftime("%Y-%m-%d %H:%M")
    if lines:
        # 번역 녹음은 원문 다음 줄에 번역을 붙인다
        convo = [(f"[{_fmt_ts(ln['start'])}] ", speaker_label(ln["speaker"], names),
                  ln["text"] + (f"\n  → {ln['tr']}" if ln.get("tr") else "")) for ln in lines]
    else:
        convo = [("", "", data.get("transcript") or "")]
    if fmt == "txt":
        body = "\n".join(f"{ts}{who}: {text}" if who else text for ts, who, text in convo) + "\n"
        media = "text/plain; charset=utf-8"
    else:
        summ = "\n\n".join(f"## {sumdoc.NAMES[k]}\n\n{re.sub('^#', '##', t, flags=re.M)}"  # 요약의 ## → ###
                           for k in sumdoc.KINDS if (t := summary_text(rec_id, k, "md"))) or "## 요약\n\n요약이 없어요."
        title = (f"# {data['title']} ({when})" if data.get("title") else f"# 녹음 {when}") + \
            (f" · {data['filename']}" if data.get("filename") else "")
        convo_md = "\n\n".join(f"**{who}** `{ts.strip()[1:-1]}`  \n{text}" if who else text for ts, who, text in convo)
        body = f"{title}\n\n{summ}\n\n## 대화\n\n{convo_md}\n"
        media = "text/markdown; charset=utf-8"
        fmt = "md"
    # 이름을 붙였으면 파일 이름에도 (파일 이름에 못 쓰는 글자는 _로)
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", data.get("title") or "").strip(" ._")[:60]
    fname = f"{safe}_{local.strftime('%Y%m%d_%H%M')}.{fmt}" if safe else f"음성노트_{local.strftime('%Y%m%d_%H%M')}.{fmt}"
    return Response(body, media_type=media, headers={
        "Content-Disposition": f"attachment; filename=\"voice-note.{fmt}\"; filename*=UTF-8''{quote(fname)}"})


@app.get("/api/recordings/{rec_id}/translation")
def get_translation(rec_id: str):
    """실시간 번역 녹음의 번역 결과 (언어 쌍, 줄마다 원문·번역, 지연 통계). 번역 녹음이 아니면 404"""
    path = TRANSLATIONS_DIR / f"{rec_id}.json"
    if not path.exists():
        raise HTTPException(404, "번역 결과가 없어요")
    return json.loads(path.read_text(encoding="utf-8"))


def summary_input(result: dict, names: dict | None = None) -> str:
    """번역 녹음의 요약에 넣을 글: 한국어가 아닌 줄은 한국어 번역을 같이 붙인다 (요약은 한국어로 쓰고, 일본어 원문만 주면
    gemma가 뜻을 덜 잡는다). 한국어 줄은 원문 그대로"""
    lines = result.get("lines") or []
    if not lines:
        return result.get("text", "")
    multi = result.get("speakers", 0) >= 2
    out = []
    for ln in lines:
        text = ln["text"]
        if ln.get("lang") not in (None, "ko") and ln.get("tr") and ln.get("tr_lang", "ko") == "ko":
            text = f"{text} (한국어: {ln['tr']})"
        out.append(f"[{speaker_label(ln['speaker'], names)}] {text}" if multi or names else text)
    return "\n".join(out)


# ---------- 실시간 스트리밍 ----------
# 브라우저 → (WebSocket, 16kHz int16 PCM) → StreamSession → 워커. 연결이 끊겨도 세션은 RESUME_SEC 동안 유지되어
# 같은 id로 다시 붙으면 서버가 받은 지점부터 이어 받는다. 그 안에 안 돌아오면 받은 데까지로 마무리한다.
SESSIONS: dict[str, StreamSession] = {}
FINISH_SEC = float(os.environ.get("STREAM_FINISH_SEC", "30"))  # 녹음을 멈춘 뒤 마지막 글이 이만큼 나아가지 않으면 그만 기다린다
RESUME_SEC = int(os.environ.get("STREAM_RESUME_SEC", "120"))
TRANSLATE_LANGS = {"ko", "en", "ja"}  # 실시간 번역 탭에서 고를 수 있는 언어 (한국어↔영어, 한국어↔일본어)
# 둘이 아닌 언어 묶음은 이것만: 한·일 회의에 영어가 섞일 때 (영어 말도 한국어로, 한국어 말은 일본어로)
TRANSLATE_MULTI = (["ko", "ja", "en"],)
# 저전력(녹음만): 밖에서 오래 쓰다 화면이 꺼지거나 탭이 정리될 수 있어 더 오래 기다린다
RECORD_RESUME_SEC = int(os.environ.get("STREAM_RECORD_RESUME_SEC", "600"))


# 실시간 받아쓰기 엔진: auto(기본) | apple | whisper.
# auto: 워커에 Apple 받아쓰기 도우미가 있고 고른 언어의 언어팩이 모두 설치돼 있으면 apple (macOS 26 이상 Mac),
# 아니면 whisper. 설정 화면에서 고른 값이 먼저고(settings.stt_engine), 없으면 .env의 STT_ENGINE(실시간 번역 탭)과
# NOTES_STT_ENGINE(녹음·요약 탭, 한국어 ko-KR 하나)이다. whisper를 고르면 Whisper만 쓴다: 녹음 도중에 Apple로 넘어가지 않는다
# 녹음·요약 탭은 Apple로 바꿔도 녹음 뒤 정밀 처리(whisper)·화자 분리·요약은 그대로다
STT_LANG_NAMES = {"ko": "한국어", "en": "영어", "ja": "일본어"}


def stt_status(pair: list[str], notes: bool = False) -> dict:
    """{"setting": 고른 값, "engine": 쓸 엔진, "reason": whisper인 까닭, "missing": 언어팩이 없는 언어, "installable": 받을 수 있는 언어}"""
    setting = settings.stt_engine("notes" if notes else "translate")
    if setting == "whisper":
        return {"setting": setting, "engine": "whisper", "reason": power.whisper_name() if WINDOWS else "설정에서 고름", "missing": [], "installable": []}
    return {"setting": setting, **apple_status(pair)}


def apple_status(pair: list[str]) -> dict:
    """Apple을 먼저 쓸 때 실제로 쓸 엔진과, Apple을 못 쓰면 그 까닭"""
    info = power.info("locales", "/live/locales", 20)  # 워커가 꺼져 있으면 지난번에 안 값
    if info is None:  # 한 번도 물은 적이 없다: Apple로 시작해 보고, 안 되면 녹음 중에 Whisper로 바꾼다
        return {"engine": "apple", "reason": None, "missing": [], "installable": []}
    if not info.get("available"):
        return {"engine": "whisper", "reason": info.get("reason") or "Apple 받아쓰기를 쓸 수 없는 컴퓨터예요",
                "missing": [], "installable": []}
    locs = info.get("map", {})
    supported, installed = set(info.get("supported", [])), set(info.get("installed", []))
    names = lambda xs: ", ".join(STT_LANG_NAMES.get(x, x) for x in xs)
    unsupported = [x for x in pair if locs.get(x) not in supported]
    missing = [x for x in pair if x not in unsupported and locs.get(x) not in installed]
    if unsupported:
        return {"engine": "whisper", "reason": f"Apple이 지원하지 않는 언어: {names(unsupported)}",
                "missing": missing, "installable": missing}
    if missing:
        return {"engine": "whisper", "reason": f"언어팩이 없어요: {names(missing)}", "missing": missing,
                "installable": missing}
    return {"engine": "apple", "reason": None, "missing": [], "installable": []}


@app.get("/api/stt/status")
def get_stt_status(langs: str = "ko,en", notes: int = 0):
    """notes=1: 녹음·요약 탭 (한국어 하나)"""
    if notes:
        return stt_status(["ko"], notes=True)
    pair = [x for x in langs.split(",") if x in TRANSLATE_LANGS][:2]
    return stt_status(pair)


@app.post("/api/stt/install")
def install_language(lang: str = Form(...)):
    """번역 탭의 "언어팩 받기" 버튼. macOS가 시스템에 언어팩을 내려받는다 (사용자가 눌렀을 때만)"""
    if lang not in TRANSLATE_LANGS:
        raise HTTPException(400, "모르는 언어예요")
    try:
        with power.use(timeout=60):
            r = requests.post(f"{WORKER_URL}/live/install", data={"lang": lang}, timeout=900)
    except power.Failed as e:
        raise HTTPException(503, str(e))
    except requests.RequestException as e:
        raise HTTPException(502, f"워커에 연결할 수 없어요: {e}")
    if r.status_code != 200:
        raise HTTPException(r.status_code, r.text[:300])
    return r.json()


def plain_langs(langs: list[str]) -> list[str] | None:
    """번역에 쓴 언어 묶음을 다시 받아쓰기에서 고를 수 있는 묶음으로. 한국어만이면 None"""
    return STT_LANGS[2] if "en" in langs else STT_LANGS[1] if "ja" in langs else None


def translate_pair(langs: str) -> list[str] | None:
    """실시간 번역의 언어 묶음 (ko,en | ko,ja | ko,ja,en). 올바르지 않으면 None"""
    pair = [x for x in langs.split(",") if x in TRANSLATE_LANGS][:3]
    if len(pair) == 3 and pair not in TRANSLATE_MULTI:
        pair = pair[:2]
    return pair if len(pair) in (2, 3) and len(set(pair)) == len(pair) else None


async def change_mode(sess: StreamSession, data: dict) -> dict:
    """녹음 중에 녹음 ↔ 번역 화면을 바꾼다. 같은 녹음에 이어지고 소리 저장은 끊기지 않는다. 화면에 돌려줄 답"""
    at, view = data.get("at"), data.get("mode")   # at: 누른 때 (화면이 보낸 소리의 초). 끊겼다 다시 붙은 뒤에 와도 그 자리부터 바꾼다
    at = min(max(0.0, float(at)), sess.now + 600) if isinstance(at, (int, float)) else sess.now
    langs = translate_pair(str(data.get("langs") or "")) if view == "translate" else str(data.get("langs") or "ko").split(",")
    seq = {"type": "mode", "seq": data.get("seq")}
    if view not in ("notes", "translate") or not langs or view == "notes" and langs not in STT_LANGS:
        return {**seq, "error": "바꿀 화면이나 언어가 올바르지 않아요", **mode_of(sess)}
    st = await asyncio.to_thread(stt_status, langs[:2], view == "notes")
    if getattr(sess, "finalizing", False):
        return {**seq, "error": "녹음을 마무리하는 중이에요", **mode_of(sess)}
    if len(langs) > 1 and not sess.ollama_on:
        sess.ollama_on = True
        power.ollama_begin()
    # Apple로 받아쓰다가 새 언어의 언어팩이 없으면 Whisper로. Whisper로 받아쓰던 녹음은 Whisper로 이어 간다
    if sess.request_mode(view, langs, st["engine"], st["reason"], bool(data.get("glossary_on", True)), at):
        sess.wake_task = asyncio.create_task(wake_worker(sess))
    if len(langs) > 1 and (_must_meta(sess.id).get("mode") != "translate"):  # 서버가 다시 시작돼도 이 언어들로 받아쓰게
        patch_meta(sess.id, stt_langs=plain_langs([*sess.all_langs, *langs]), live=True, record_only=None)
    return {**seq, **mode_of(sess)}


def mode_of(sess: StreamSession) -> dict:
    """notes: 한 번이라도 녹음 화면이었나 (끝난 뒤 회의로 처리한다)"""
    return {"mode": sess.shown, "langs": sess.shown_langs, "notes": sess.notes or sess.shown != "translate"}


def resume_sec(sess: StreamSession) -> int:
    return RECORD_RESUME_SEC if sess.record_only else RESUME_SEC


async def finalize_stream(sess: StreamSession) -> None:
    if getattr(sess, "finalizing", False):
        return
    sess.finalizing = True
    patch_meta(sess.id, status="finishing")
    end = time.monotonic() + FINISH_SEC
    if not sess.ready and not sess.wake_failed:  # 워커가 켜지기 전에 멈췄다: 모아 둔 소리까지 받아쓰게 조금 기다린다
        await asyncio.wait({sess.wake_task}, timeout=FINISH_SEC * 2 / 3)
    sess.gone.set()
    task, seen, given_up = asyncio.create_task(sess.finish()), sess.progress(), None
    while not (await asyncio.wait({task}, timeout=max(1.0, end - time.monotonic())))[0]:
        if sess.progress() == seen:  # 멈춰 있다
            given_up = f"{FINISH_SEC:.0f}초 동안 나아가지 않음"
            task.cancel()
            await asyncio.wait({task}, timeout=2)
            power.stuck()
            break
        end, seen = time.monotonic() + FINISH_SEC, sess.progress()
    else:
        given_up = task.exception()
    if given_up:  # 지금까지 나온 글로 마무리한다. 소리는 이미 모두 저장돼 있다
        print(f"[voice-notes] {sess.id} 실시간 마무리를 그만둠 (녹음은 저장): {given_up}")
        sess.abandon()
        await sess.http.aclose()
    SESSIONS.pop(sess.id, None)

    wav = RECORDINGS_DIR / f"{sess.id}.wav"
    await asyncio.to_thread(pcm_to_wav, sess.pcm_path, wav)
    sess.pcm_path.unlink(missing_ok=True)

    if getattr(sess, "ollama_on", False):
        power.ollama_end()
    if not sess.record_only and sess.worked:
        live_text = sess.transcript_text()
        (TRANSCRIPTS_DIR / f"{sess.id}.live.txt").write_text(live_text, encoding="utf-8")
        (TRANSCRIPTS_DIR / f"{sess.id}.live.json").write_text(
            json.dumps({"lines": sess.lines, "stats": sess.stats}, ensure_ascii=False, indent=1), encoding="utf-8")
        # 텍스트로 만들 때까지는 실시간 결과를 임시 글로 보여준다 (정밀 처리가 끝나면 덮어씀)
        (TRANSCRIPTS_DIR / f"{sess.id}.txt").write_text(live_text, encoding="utf-8")

    if sess.notes and sess.worked:
        await finalize_notes(sess)
        return
    if sess.langs and sess.worked:
        await finalize_translate(sess)
        return

    entry = dict(get_meta(sess.id) or {"id": sess.id, "created_at": utc_now()})
    as_plain_recording(entry)  # 번역 녹음인데 워커가 끝내 안 켜졌다: 글이 없으니 보통 녹음처럼 나중에 텍스트로 만들게 한다
    entry.update(status="recorded", duration=round(sess.now, 3))
    sess._close_zero()
    # 화면 꺼짐 등으로 녹음이 멈춘 구간: 결과 화면에 알려 준다
    entry.update(muted=sess.muted or None, gaps=sess.gaps or None)
    if not sess.record_only:
        entry.update(live_stats={**sess.stats, "stt_sec": round(sess.stats["stt_sec"], 2),
                             "recluster_sec": round(sess.stats["recluster_sec"], 2),
                             "recluster_max_sec": round(sess.stats["recluster_max_sec"], 3),
                             "speakers": len({ln["speaker"] for ln in sess.lines})})
    upsert_meta(entry)


async def finalize_translate(sess: StreamSession) -> None:
    keep = ("speaker", "start", "end", "text", "lang", "tr", "fix", "nuance")
    lines = [{k: ln[k] for k in keep if k in ln} for ln in sess.lines]
    speakers = len({ln["speaker"] for ln in lines})
    result = {"text": " ".join(ln["text"] for ln in lines), "lines": lines, "speakers": speakers,
              "duration": round(sess.now, 3), "langs": sess.langs}
    transcript = format_transcript(result)
    (TRANSCRIPTS_DIR / f"{sess.id}.txt").write_text(transcript, encoding="utf-8")
    (TRANSCRIPTS_DIR / f"{sess.id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    (TRANSCRIPTS_DIR / f"{sess.id}.live.json").write_text(
        json.dumps({"lines": sess.lines, "stats": sess.stats}, ensure_ascii=False, indent=1), encoding="utf-8")
    stats = save_translation(sess, lines)
    sess._close_zero()
    entry = dict(get_meta(sess.id) or {"id": sess.id, "created_at": utc_now()})
    # 실시간 결과(원문·번역)가 그대로 최종 결과다 (한국어 정밀 처리를 하면 영어 줄이 망가진다). 요약은 버튼으로 만든다
    if names := sess.speaker_names():  # 등록한 목소리로 붙인 이름 (이미 정한 이름은 그대로 둔다)
        entry["speaker_names"] = {str(k): v for k, v in names.items()} | (entry.get("speaker_names") or {})
    entry.update(status="done", processed_at=utc_now(), duration=round(sess.now, 3), speakers=speakers,
                 muted=sess.muted or None, gaps=sess.gaps or None, translation=stats,
                 live_stats={**sess.stats, "stt_sec": round(sess.stats["stt_sec"], 2),
                             "recluster_sec": round(sess.stats["recluster_sec"], 2),
                             "recluster_max_sec": round(sess.stats["recluster_max_sec"], 3), "speakers": speakers})
    upsert_meta(entry)


def save_translation(sess: StreamSession, lines: list[dict]) -> dict:
    """녹음 중에 한 번역을 발화마다 남긴다. 번역 통계를 돌려준다"""
    TRANSLATIONS_DIR.mkdir(parents=True, exist_ok=True)
    stats = sess.translation_summary()
    utts = [{k: u.get(k) for k in ("speaker", "start", "end", "text", "lang", "tr", "tr_lag", "draft", "draft_lag", "fix", "fixed",
                                    "apple_text", "terms", "nuance", "spk_lag", "truncated")}
            for u in sess.utts]
    (TRANSLATIONS_DIR / f"{sess.id}.json").write_text(json.dumps(
        {"langs": sess.all_langs, "lines": lines, "utterances": utts, "stats": stats}, ensure_ascii=False, indent=1), encoding="utf-8")
    return stats


async def finalize_notes(sess: StreamSession) -> None:
    """회의 녹음: 실시간 결과를 그대로 글로 저장한다 (Whisper 다시 받아쓰기·화자 나누기는 하지 않는다. '정확하게 다시 만들기'로만).
    이어서 등록한 목소리로 다시 맞추고(CPU) 요약 순위대로 요약한다 (after_notes)"""
    sess._close_zero()
    result = sess.notes_result()
    entry = dict(get_meta(sess.id) or {"id": sess.id, "created_at": utc_now()})
    for k in ("mode", "langs", "stt_langs"):  # 번역 화면을 오간 녹음도 회의로 둔다 (번역은 줄마다 남아 있다)
        entry.pop(k, None)
    if plain_langs(sess.all_langs):
        entry["stt_langs"] = plain_langs(sess.all_langs)
    if names := sess.speaker_names():  # 녹음 중에 등록한 목소리로 붙인 이름 (이미 정한 이름은 그대로 둔다)
        entry["speaker_names"] = {str(k): v for k, v in names.items()} | (entry.get("speaker_names") or {})
    people = VOICES.ready(entry.get("voice_people")) if result["words"] else {}
    if not people:
        fix_terms(result)  # 목소리로 다시 맞추면 줄을 새로 만드니 그 뒤에 고친다
    (TRANSCRIPTS_DIR / f"{sess.id}.txt").write_text(format_transcript(result, entry.get("speaker_names") or {}), encoding="utf-8")
    (TRANSCRIPTS_DIR / f"{sess.id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    summarize = bool(settings.engines()) and bool(result["text"].strip())
    left = untranslated(sess.id)
    after = bool(people) or summarize or bool(left)
    entry.update(status="summarizing" if after else "done", processed_at=utc_now(), duration=round(sess.now, 3),
                 speakers=result["speakers"], stt_engine=sess.engine, muted=sess.muted or None, gaps=sess.gaps or None,
                 live_stats={**sess.stats, "stt_sec": round(sess.stats["stt_sec"], 2),
                             "recluster_sec": round(sess.stats["recluster_sec"], 2),
                             "recluster_max_sec": round(sess.stats["recluster_max_sec"], 3), "speakers": result["speakers"]},
                 **({"translation": save_translation(sess, result["lines"])} if sess.translator is not None else {}),
                 **({"modes": sess.modes} if len(sess.modes) > 1 else {}))
    if sess.text_from >= 10:  # 글 없이 녹음만 한 앞부분이 있다: 그것 없이 요약하지 않고 화면에서 묻는다
        entry["text_check"] = {"head": round(sess.text_from)}
    if people:
        entry["voice_step"] = True
    upsert_meta(entry)
    if after:
        asyncio.create_task(asyncio.to_thread(after_notes, sess.id, bool(people)))


def after_notes(rec_id: str, match: bool) -> None:
    """회의 녹음이 끝난 뒤: 등록한 목소리로 다시 맞추기 → 빠진 번역 → 요약 (요약 순위대로. 순위에 넣을 때 보내기를 허락받았다).
    [중지]를 누르면 거기서 멈추고 실시간 글은 그대로 둔다"""
    try:
        if match:
            job = start_job(rec_id)
            try:
                auto_match(rec_id, job)
            except settings.Stopped:
                patch_meta(rec_id, status="done", voice_step=None)
                return
            except Exception as e:
                print(f"[voice-notes] {rec_id} 등록한 목소리로 맞추지 못함 (실시간 화자 그대로): {type(e).__name__}: {e}")
                patch_meta(rec_id, voice_match={"error": True})
            finally:
                end_job(rec_id, job)
            patch_meta(rec_id, voice_step=None)
        engs = settings.engines() if summary_source(rec_id).strip() else []
        bad = ((get_meta(rec_id) or {}).get("text_check") or poor_text(rec_id)) if engs else None
        if bad:  # 엉뚱한 글로 요약하지 않는다. 다시 만들지 그대로 요약할지는 화면에서 고른다
            print(f"[voice-notes] {rec_id} 받아쓴 글이 정확하지 않은 것 같아 요약을 멈춤: {bad}")
            patch_meta(rec_id, text_check=bad)
        if not engs or bad:
            if untranslated(rec_id):
                translate_new_lines(rec_id)  # 끝나면 done
            else:
                patch_meta(rec_id, status="done")
            return
        with _meta_lock:
            patch_meta(rec_id, status="summarizing", summary_error=None, summary_fail=None, summary_run=engs[0].public())
            job = start_job(rec_id, engs)
        resummarize(rec_id, "both", -540, job)
    except Exception as e:
        print(f"[voice-notes] {rec_id} 녹음 뒤 처리 실패: {type(e).__name__}: {e}")
        patch_meta(rec_id, status="done", voice_step=None)


def live_translations(rec_id: str, lines: list[dict]) -> None:
    """화자를 다시 맞춰 줄을 새로 만든 뒤: 줄의 글이 녹음 중에 번역한 발화들을 이은 것과 같으면 그 번역을 그대로 붙인다"""
    try:
        utts = json.loads((TRANSLATIONS_DIR / f"{rec_id}.json").read_text(encoding="utf-8"))["utterances"]
    except (OSError, ValueError, KeyError):
        return
    norm = lambda t: re.sub(r"\s+", "", t or "")
    for ln in lines:
        if ln.get("lang") in (None, "ko") or ln.get("tr"):
            continue
        mine = [u for u in utts if u.get("text") and ln["start"] - 0.05 <= (u["start"] + u["end"]) / 2 <= ln["end"] + 0.05]
        if mine and all(u.get("tr") or u.get("lang") == "ko" for u in mine) and norm("".join(u["text"] for u in mine)) == norm(ln["text"]):
            ln["tr"], ln["tr_lang"] = " ".join(u.get("tr") or u["text"] for u in mine), "ko"


def poor_text(rec_id: str) -> dict | None:
    """방금 받아쓴 글이 나빠 보이면 그 숫자들. 확인하지 못하면 괜찮은 것으로 본다"""
    try:
        result = json.loads((TRANSCRIPTS_DIR / f"{rec_id}.json").read_text(encoding="utf-8"))
        m = quality.measure(result, speech_spans(rec_id, result))
        print(f"[voice-notes] {rec_id} 글 상태: {m} 확신 {(result.get('live') or {}).get('conf')}")
        return m if quality.poor(m) else None
    except Exception as e:
        print(f"[voice-notes] {rec_id} 글 상태를 확인하지 못함: {type(e).__name__}: {e}")
        return None


def auto_match(rec_id: str, job: Job) -> None:
    """방금 끝난 회의 녹음의 화자를 등록한 목소리로 다시 정한다 (voices/match와 같은 방식, 워커 CPU). data/voices.json은 읽기만 한다"""
    path, json_path = find_audio_path(rec_id), TRANSCRIPTS_DIR / f"{rec_id}.json"
    entry, result = _must_meta(rec_id), json.loads(json_path.read_text(encoding="utf-8"))
    people = VOICES.ready(entry.get("voice_people"))
    if path is None or not people or not result.get("words"):
        return
    spans = [[w["start"], w["end"]] for w in result["words"]]
    wins, embs = embed_spans(path, spans, voices.WIN, voices.HOP, join=True, run=job, timeout=90)
    job.begin_save()
    with _edit_lock:
        entry = _must_meta(rec_id)
        cache = {(ln.get("lang"), ln["text"]): ln["tr"] for ln in result["lines"] if ln.get("tr")}
        fields, count = voices.apply(entry, result, result, people, wins, embs)
        live_translations(rec_id, result["lines"])
        fix_terms(result)
        translate_foreign(result, cache, local_only=True)
        _write_result(rec_id, result, json_path, fields.get("speaker_names") or {})
        patch_meta(rec_id, speakers=result.get("speakers"), **fields)
    print(f"[voice-notes] {rec_id} 등록한 목소리로 맞춤: {count}")


async def expire_if_abandoned(sess: StreamSession, seq: int) -> None:
    await asyncio.sleep(resume_sec(sess))
    # seq: 그 사이 다시 붙었다 또 끊긴 경우, 예전 끊김 기준으로 일찍 마무리하지 않는다
    if sess.ws is None and sess.id in SESSIONS and sess.disc_seq == seq:
        print(f"[voice-notes] {sess.id} 재연결이 없어 받은 데까지로 마무리합니다")
        await finalize_stream(sess)


async def wake_worker(sess: StreamSession) -> None:
    """녹음은 이미 저장되고 있다. 워커가 준비되면 그동안 모은 소리부터 받아쓰게 한다. 못 켜면 30초마다 다시 해 본다"""
    while sess.id in SESSIONS and not sess.ready:
        try:
            await asyncio.to_thread(power.ensure, sess.gone)
        except settings.Stopped:
            return
        except Exception as e:
            if not sess.wake_failed:
                print(f"[voice-notes] {sess.id} 받아쓰기 프로그램을 켜지 못함 (녹음은 계속): {e}")
                try:
                    await sess.ws.send_json({"type": "warning", "message": f"받아쓰기를 준비하지 못했어요. 녹음은 계속 저장돼요. ({e})"})
                except Exception:
                    pass
            sess.wake_failed, sess.activity = True, "offline"
            await asyncio.sleep(30)
            continue
        sess.start_listening()


async def ticker(sess: StreamSession) -> None:
    # 새 오디오가 쌓이는 대로 전사를 갱신해서 붙어 있는 클라이언트에 보낸다
    acked = -1
    while sess.id in SESSIONS and not getattr(sess, "finalizing", False):
        await asyncio.sleep(0.25)
        if sess.ollama_on and not sess.translating():  # 녹음 화면으로 돌아왔고 남은 번역도 끝났다: 번역 모델을 내린다
            sess.ollama_on = False
            power.ollama_end()
        try:
            changed = await sess.tick()
            sess.last_error = None
        except Exception as e:
            sess.stats["errors"] += 1
            changed = False
            if sess.last_error is None and sess.ws:
                try:
                    await sess.ws.send_json({"type": "warning", "message": "실시간 변환이 잠시 멈췄어요. 녹음은 계속 저장돼요."})
                except Exception:
                    pass
            sess.last_error = str(e)
            if isinstance(e, httpx.ConnectError) and sess.wake_task.done():  # 워커가 꺼졌다: 다시 켜고 그동안의 소리는 모아 둔다
                sess.ready, sess.activity = False, "preparing"
                sess.wake_task = asyncio.create_task(wake_worker(sess))
            await asyncio.sleep(2)
        ws = sess.ws
        if ws is None:
            continue
        try:
            if changed or sess.take_tr_dirty():
                await ws.send_json(sess.update_message())
            if (sess.activity, sess.quiet) != getattr(sess, "activity_sent", None):
                # 받아쓰는 중 / 조용함: 화면이 가만히 있지 않고 듣고 있다는 걸 보여 준다
                sess.activity_sent = (sess.activity, sess.quiet)
                await ws.send_json({"type": "state", "state": sess.activity, "quiet": sess.quiet})  # quiet: 말소리가 작다
            if sess.total != acked:
                acked = sess.total
                await ws.send_json({"type": "ack", "received": sess.total})
        except Exception:
            pass


PACK = True              # 줄여 보낸 소리(server/pack.py)를 받는다. 시험에서 끄면 이것을 모르는 옛 노트북처럼 답한다
PACK_BAD = 1007          # 풀지 못했거나 자리가 어긋나 연결을 닫을 때의 번호. 녹음은 살아 있고, 다시 붙으면 received부터 받는다


@app.websocket("/ws/stream")
async def stream_ws(ws: WebSocket, resume: str = "", num_speakers: int = 0, spk_sim: float = 0.0, mode: str = "",
                    reload: int = 0, langs: str = "ko,en", engine: str = "", glossary_on: int = 0, refine: int = -1,
                    light: int = 0, stt_langs: str = "ko", pack: int = 0):
    await ws.accept()
    packed, broken = PACK and pack == 1, False      # 연결마다 정한다: 이어 붙을 때 바뀌어도 된다
    sess = SESSIONS.get(resume) if resume else None
    if resume and (sess is None or getattr(sess, "finalizing", False)):
        await ws.send_json({"type": "error", "message": "이어서 녹음할 세션이 없어요 (이미 마무리됨)."})
        await ws.close()
        return
    if sess is None:
        rec_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
        # spk_sim: 실시간 화자 판별 기준값 (0이면 기본값). 튜닝용
        # mode=record: 저전력(녹음만). 오디오만 저장하고 멈춘 뒤 정밀 처리만 한다
        record_only = mode == "record"
        # stt_langs: 회의 언어. 실시간 화면은 한국어로만 받아쓰고, 멈춘 뒤 정밀 처리가 이 언어들로 받아쓴다
        picked = stt_langs.split(",") if mode != "translate" and stt_langs.split(",") in STT_LANGS[1:] else None
        # mode=translate: 번역 화면에서 시작한 녹음. 언어 묶음 안에서 언어를 감지하고 확정된 외국어 발화를 한국어로 번역한다.
        # 녹음 중에 {"type": "mode"}로 녹음 화면과 번역 화면을 오갈 수 있다 (change_mode)
        pair = translate_pair(langs) if mode == "translate" else None
        if mode == "translate" and pair is None:
            await ws.send_json({"type": "error", "message": "번역할 언어 쌍이 올바르지 않아요."})
            await ws.close()
            return
        # 받아쓰기 엔진. engine=apple|whisper, refine=0|1(혼합 방식)로 이번 녹음만 정할 수 있다 (시험용)
        # 회의 녹음도 번역 녹음과 같은 길로 받아쓴다 (Apple 기본, 고장 나면 Whisper). 회의 언어에 ja/en이 있으면 그 발화만 번역한다
        notes = None if pair is not None or record_only else (picked or ["ko"])
        eng = "whisper"
        if engine in ("apple", "whisper"):
            eng = engine
        elif pair:
            eng = (await asyncio.to_thread(stt_status, pair[:2]))["engine"]  # Apple은 앞 두 언어만 띄운다
        elif notes:
            eng = (await asyncio.to_thread(stt_status, notes[:2], True))["engine"]
        sess = StreamSession(rec_id, RECORDINGS_DIR / f"{rec_id}.pcm", WORKER_URL, num_speakers, spk_sim,
                             glossary=glossary(), terms=GLOSSARY.load()["terms"], record_only=record_only,
                             translate=pair or notes, engine=eng, tr_glossary=bool(glossary_on) if pair else True,
                             refine=None if refine < 0 else bool(refine),
                             people=VOICES.ready(), notes=bool(notes))
        sess.set_light(light)  # 가볍게 (번역 속도 우선): 한·일(+영어)만, 녹음 중에도 {"type": "light"}로 바꾼다
        SESSIONS[rec_id] = sess  # 이때부터 워커가 저절로 꺼지지 않는다
        sess.ollama_on = bool(pair or sess.translator is not None)
        if sess.ollama_on:
            power.ollama_begin()
        upsert_meta({"id": rec_id, "created_at": utc_now(), "status": "recording",
                     "live": not record_only, "record_only": record_only or None,
                     "num_speakers": num_speakers or None,
                     **({"stt_engine": eng} if not record_only else {}),
                     **({"stt_langs": picked} if picked else {}),
                     **({"mode": "translate", "langs": pair} if pair else {})})
        if not record_only:
            sess.wake_task = asyncio.create_task(wake_worker(sess))
        asyncio.create_task(ticker(sess))
    elif reload:
        # 페이지가 다시 불러와져 브라우저에 남은 오디오가 없다: 끊긴 동안은 녹음되지 않은 구간으로 남긴다
        lost = time.time() - sess.disc_at if sess.ws is None and getattr(sess, "disc_at", None) else 0.0
        sess.gaps.append({"at": round(sess.now, 1), "lost": round(lost)})
    sess.activity_sent = None
    sess.ws, sess.remote = ws, not auth.is_local(ws.scope)  # remote: 휴대폰 등 외부 주소로 녹음 중 (그동안 외부 주소를 끄지 않는다)
    await ws.send_json({"type": "session", "id": sess.id, "received": sess.total, **mode_of(sess), **({"pack": 1} if packed else {})})
    if resume:
        await ws.send_json({**sess.update_message(), "from": 0, "lines": sess.lines})

    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect()
            if msg.get("bytes"):
                if sess.ws is ws:  # 새 연결로 바뀐 뒤에 온 옛 연결의 소리는 버린다 (received부터 다시 보내므로 두 번 들어간다)
                    data = msg["bytes"]
                    if packed:
                        try:
                            at, data = unpack(data)
                            if at != sess.total % 2 ** 32:
                                raise ValueError(f"자리가 다름 (받은 {sess.total}, 온 {at})")
                        except ValueError as e:
                            print(f"[voice-notes] {sess.id} 줄인 소리를 받지 못해 연결을 닫음 (녹음은 이어짐): {e}")
                            broken = True
                            raise WebSocketDisconnect(PACK_BAD)
                    sess.feed(data)
            elif msg.get("text"):
                data = json.loads(msg["text"])
                if data.get("type") == "light":
                    await ws.send_json({"type": "light", "on": sess.set_light(data.get("on"))})
                elif data.get("type") == "mode" and sess.ws is ws:
                    await ws.send_json(await change_mode(sess, data))
                elif data.get("type") == "stop":
                    sess.ws = None
                    await finalize_stream(sess)
                    await ws.send_json({"type": "final", "id": sess.id, "lines": sess.lines,
                                        "transcript": sess.transcript_text()})
                    await ws.close()
                    return
    except WebSocketDisconnect:
        if sess.ws is ws:
            sess.ws = None
            sess.disc_at = time.time()
            sess.disc_seq = getattr(sess, "disc_seq", 0) + 1
            asyncio.create_task(expire_if_abandoned(sess, sess.disc_seq))
        if broken:  # 끊긴 것으로 적은 뒤에 닫는다: 닫는 인사를 기다리는 동안 새 연결이 와도 된다
            try:
                await ws.close(PACK_BAD)
            except Exception:
                pass  # 그사이 상대가 먼저 끊었다


@app.get("/api/stream/{rec_id}")
def stream_status(rec_id: str):
    """페이지를 다시 불러온 뒤 "이어서 녹음"을 보여 줄지: 서버가 아직 이 녹음을 기다리고 있는지"""
    sess = SESSIONS.get(rec_id)
    if sess is None or getattr(sess, "finalizing", False):
        return {"alive": False, "finishing": sess is not None}
    left = resume_sec(sess) - (time.time() - sess.disc_at) if sess.ws is None and getattr(sess, "disc_at", None) else None
    return {"alive": True, "connected": sess.ws is not None, "received": sess.total, "seconds": round(sess.now, 1),
            "record_only": sess.record_only, "remote": bool(getattr(sess, "remote", False)), "seconds_left": round(left) if left is not None else None,
            "translate": sess.shown_langs if sess.shown == "translate" else None}


# ---------- 휴대폰 진단 기록 ----------
# 녹음 시작이 멈추는 단계를 찾으려고, 브라우저가 단계마다 짧게 남긴다 (data/client_log.jsonl).
# 개인정보 없이 단계 이름·시각·에러 이름·UA만 남기고, 한 줄 길이와 파일 크기를 제한한다
CLIENT_LOG = DATA_DIR / "client_log.jsonl"
CLIENT_LOG_MAX = 5 * 1024 * 1024


@app.post("/api/client-log")
async def client_log(request: Request):
    try:
        body = json.loads((await request.body())[:8000] or b"{}")
    except ValueError:
        raise HTTPException(400, "bad json")
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list):
        raise HTTPException(400, "events required")
    now = utc_now("milliseconds")
    ua = request.headers.get("user-agent", "")[:200]
    lines = []
    for ev in events[:50]:
        if isinstance(ev, dict):
            line = {"at": now, "page": str(body.get("page", ""))[:16], "ua": ua,
                    **{str(k)[:30]: (v if isinstance(v, (int, float, bool)) or v is None else str(v)[:200]) for k, v in ev.items()}}
            lines.append(json.dumps(line, ensure_ascii=False))
    if CLIENT_LOG.exists() and CLIENT_LOG.stat().st_size > CLIENT_LOG_MAX:
        CLIENT_LOG.replace(CLIENT_LOG.with_suffix(".old.jsonl"))
    with CLIENT_LOG.open("a", encoding="utf-8") as f:
        f.write("".join(l + "\n" for l in lines))
    return {"ok": True}


app.include_router(auth.make_router(_only_this_mac))


def why_busy(name: str) -> str | None:
    """받아쓰기 프로그램(worker)이나 외부 주소(tunnel)를 지금 끄면 안 되는 까닭"""
    if name == "tunnel":
        return "휴대폰에서 녹음하는 중이라 끌 수 없어요" if any(getattr(s, "remote", False) for s in SESSIONS.values()) else None
    if SESSIONS:
        return "녹음하거나 마무리하는 중이라 끌 수 없어요"
    now = {i.get("status") for i in read_meta()}
    if now & {"queued", "transcribing", "converting"}:
        return "텍스트를 만드는 중이라 끌 수 없어요"
    return "요약하거나 번역하는 중이라 끌 수 없어요" if "summarizing" in now else None


app.include_router(settings_api.make_router(_only_this_mac, DATA_DIR, stt_status, why_busy))
app.mount("/", StaticFiles(directory=os.environ.get("PUBLIC_DIR", "/app/public"), html=True), name="public")
