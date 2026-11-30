import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
RECORDINGS_DIR = DATA_DIR / "recordings"
TRANSCRIPTS_DIR = DATA_DIR / "transcripts"
SUMMARIES_DIR = DATA_DIR / "summaries"
META_FILE = DATA_DIR / "meta.json"

for d in (RECORDINGS_DIR, TRANSCRIPTS_DIR, SUMMARIES_DIR):
    d.mkdir(parents=True, exist_ok=True)

# 전사/화자 분리는 macOS에서 직접 실행하는 추론 워커(worker/app.py)가 맡는다.
# Docker 컨테이너는 Mac GPU에 접근할 수 없기 때문. 컨테이너에서는 host.docker.internal로 호스트에 닿는다.
WORKER_URL = os.environ.get("WORKER_URL", "http://host.docker.internal:8096").rstrip("/")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")

SUMMARY_PROMPT = """다음은 회의/대화를 녹음해서 텍스트로 변환한 내용이야. 아래 형식으로 한국어로 정리해줘.

## 핵심 요약
(2~3문장)

## 주요 논의 내용
- (불릿으로 정리)

## 결정 사항
- (있으면 불릿, 없으면 "없음")

## 액션 아이템
- (담당자/기한이 언급됐으면 포함, 없으면 "없음")

---
전사 내용:
{transcript}
"""

app = FastAPI(title="voice-notes")


class WorkerUnavailable(RuntimeError):
    pass


def call_worker(audio_path: Path, **fields) -> dict:
    try:
        with audio_path.open("rb") as f:
            res = requests.post(
                f"{WORKER_URL}/transcribe",
                files={"audio": (audio_path.name, f)},
                data={k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in fields.items()},
                timeout=(5, 3600),
            )
    except requests.ConnectionError as e:
        raise WorkerUnavailable("추론 워커에 연결할 수 없어요. ./vn.sh worker start 로 워커를 켜주세요.") from e
    if res.status_code == 503:
        raise WorkerUnavailable("추론 워커가 아직 모델을 불러오는 중이에요. 잠시 후 다시 시도해주세요.")
    res.raise_for_status()
    return res.json()


@app.on_event("startup")
def mark_interrupted():
    # 이전 실행 중 컨테이너가 재시작되면서 끊긴 작업은 영원히 "처리 중"으로 남으므로,
    # 재시작 시 그런 항목을 실패로 표시해 재시도 버튼이 뜨게 한다.
    items = read_meta()
    changed = False
    for item in items:
        if item.get("status") in ("transcribing", "summarizing"):
            item["status"] = "error"
            item["error"] = "서버 재시작으로 처리가 중단됐어요. 다시 시도해주세요."
            changed = True
    if changed:
        write_meta(items)


def format_transcript(result: dict) -> str:
    # 화자가 2명 이상으로 구분됐을 때만 [화자 N] 라벨을 붙인다.
    lines = result.get("lines") or []
    if result.get("speakers", 0) >= 2:
        return "\n".join(f"[화자 {ln['speaker']}] {ln['text']}" for ln in lines)
    return result.get("text", "").strip()


def read_meta() -> list[dict]:
    if not META_FILE.exists():
        return []
    return json.loads(META_FILE.read_text(encoding="utf-8"))


def write_meta(items: list[dict]) -> None:
    # 쓰는 도중 다른 요청이 읽으면 깨진 JSON을 받을 수 있어서, 임시 파일에 쓰고 원자적으로 바꿔치기한다.
    tmp_path = META_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(META_FILE)


def get_meta(rec_id: str) -> dict | None:
    return next((i for i in read_meta() if i["id"] == rec_id), None)


def upsert_meta(entry: dict) -> None:
    items = read_meta()
    items = [i for i in items if i["id"] != entry["id"]]
    items.append(entry)
    items.sort(key=lambda i: i["created_at"], reverse=True)
    write_meta(items)


def summarize(transcript: str) -> str | None:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    from anthropic import Anthropic

    client = Anthropic(api_key=api_key)
    message = client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=1500,
        messages=[{"role": "user", "content": SUMMARY_PROMPT.format(transcript=transcript)}],
    )
    return "".join(block.text for block in message.content if block.type == "text").strip()


@app.get("/health")
def health():
    try:
        worker = requests.get(f"{WORKER_URL}/health", timeout=2).json()
    except requests.RequestException:
        worker = {"ok": False}
    return {"ok": True, "worker": worker}


@app.get("/api/recordings")
def list_recordings():
    return read_meta()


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
    return entry


MAX_ATTEMPTS = 3


def process_recording(rec_id: str, audio_path: Path, attempt: int = 1) -> None:
    entry = dict(get_meta(rec_id) or {"id": rec_id, "created_at": datetime.now().isoformat()})
    entry.update(status="transcribing", attempts=attempt)
    entry.pop("error", None)
    upsert_meta(entry)
    try:
        started = time.perf_counter()
        result = call_worker(audio_path, language="ko", diarize=True,
                             num_speakers=entry.get("num_speakers") or 0)
        transcript = format_transcript(result)

        (TRANSCRIPTS_DIR / f"{rec_id}.txt").write_text(transcript, encoding="utf-8")
        # 구간별 시간/단어/화자까지 담은 원본 결과. 나중에 다시 포맷하거나 검증할 때 쓴다.
        (TRANSCRIPTS_DIR / f"{rec_id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

        entry.update(status="summarizing", duration=result.get("duration"), speakers=result.get("speakers"),
                     timing={**result.get("timing", {}), "total": round(time.perf_counter() - started, 3)})
        upsert_meta(entry)

        summary = summarize(transcript) if transcript else None
        if summary:
            (SUMMARIES_DIR / f"{rec_id}.txt").write_text(summary, encoding="utf-8")

        entry["status"] = "done"
        entry["processed_at"] = datetime.now().isoformat()
        upsert_meta(entry)
    except Exception as e:
        if attempt < MAX_ATTEMPTS:
            print(f"[voice-notes] {rec_id} 처리 실패({attempt}/{MAX_ATTEMPTS}), 재시도합니다: {e}")
            time.sleep(3)
            process_recording(rec_id, audio_path, attempt=attempt + 1)
        else:
            entry["status"] = "error"
            entry["error"] = str(e)
            upsert_meta(entry)


def find_audio_path(rec_id: str) -> Path | None:
    for p in RECORDINGS_DIR.glob(f"{rec_id}.*"):
        if not p.name.endswith(".16k.wav"):
            return p
    return None


@app.post("/api/recordings")
def create_recording(
    background_tasks: BackgroundTasks,
    audio: UploadFile = File(...),
    num_speakers: int = Form(0),  # 0이면 자동 추정
):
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
        "created_at": datetime.now().isoformat(),
        "status": "transcribing",
        "num_speakers": num_speakers or None,
    }
    upsert_meta(entry)

    background_tasks.add_task(process_recording, rec_id, audio_path)

    return {"id": rec_id, "status": "transcribing"}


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


@app.post("/api/recordings/{rec_id}/retry")
def retry_recording(rec_id: str, background_tasks: BackgroundTasks):
    entry = get_meta(rec_id)
    if entry is None:
        raise HTTPException(404, "not found")
    audio_path = find_audio_path(rec_id)
    if audio_path is None:
        raise HTTPException(404, "원본 음성 파일을 찾을 수 없어요")

    upsert_meta({**entry, "status": "transcribing"})
    background_tasks.add_task(process_recording, rec_id, audio_path)

    return {"id": rec_id, "status": "transcribing"}


app.mount("/", StaticFiles(directory="/app/public", html=True), name="public")
