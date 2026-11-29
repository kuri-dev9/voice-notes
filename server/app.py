import json
import os
import subprocess
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import soundfile as sf
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from faster_whisper import WhisperModel

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
RECORDINGS_DIR = DATA_DIR / "recordings"
TRANSCRIPTS_DIR = DATA_DIR / "transcripts"
SUMMARIES_DIR = DATA_DIR / "summaries"
META_FILE = DATA_DIR / "meta.json"

for d in (RECORDINGS_DIR, TRANSCRIPTS_DIR, SUMMARIES_DIR):
    d.mkdir(parents=True, exist_ok=True)

WHISPER_MODEL = os.environ.get("FASTER_WHISPER_MODEL", "medium")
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

PREVIEW_MODEL = os.environ.get("FASTER_WHISPER_PREVIEW_MODEL", "small")

app = FastAPI(title="voice-notes")
whisper_model: WhisperModel | None = None
preview_model: WhisperModel | None = None
diarization_pipeline = None


@app.on_event("startup")
def load_model():
    global whisper_model, preview_model, diarization_pipeline
    whisper_model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    preview_model = WhisperModel(PREVIEW_MODEL, device="cpu", compute_type="int8")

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

    hf_token = os.environ.get("HF_TOKEN")
    if hf_token:
        from pyannote.audio import Pipeline

        try:
            diarization_pipeline = Pipeline.from_pretrained(
                "pyannote/speaker-diarization-3.1", use_auth_token=hf_token
            )
        except Exception as e:
            print(f"[voice-notes] 화자 분리 모델 로드 실패, 화자 구분 없이 진행합니다: {e}")


def to_wav(src: Path) -> Path:
    wav_path = src.with_suffix(".16k.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav_path)],
        check=True, capture_output=True,
    )
    return wav_path


def tail_wav(full_wav: Path, tail_seconds: float = 6.0) -> Path:
    data, sr = sf.read(str(full_wav), dtype="float32")
    tail_samples = int(tail_seconds * sr)
    clip = data[-tail_samples:] if len(data) > tail_samples else data
    clip_path = full_wav.with_suffix(".clip.wav")
    sf.write(str(clip_path), clip, sr)
    return clip_path


def diarized_transcript(wav_path: Path, segments: list) -> str:
    diarization = diarization_pipeline(str(wav_path))
    turns = [(turn.start, turn.end, speaker) for turn, _, speaker in diarization.itertracks(yield_label=True)]
    if not turns:
        return " ".join(seg.text.strip() for seg in segments).strip()

    speaker_names: dict[str, str] = {}

    def label_for(speaker: str) -> str:
        if speaker not in speaker_names:
            speaker_names[speaker] = f"화자 {len(speaker_names) + 1}"
        return speaker_names[speaker]

    def overlap(a_start, a_end, b_start, b_end) -> float:
        return max(0.0, min(a_end, b_end) - max(a_start, b_start))

    lines = []
    last_speaker = None
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        best_turn = max(turns, key=lambda t: overlap(seg.start, seg.end, t[0], t[1]))
        speaker = label_for(best_turn[2])
        if speaker == last_speaker:
            lines[-1] += f" {text}"
        else:
            lines.append(f"[{speaker}] {text}")
            last_speaker = speaker
    return "\n".join(lines)


def read_meta() -> list[dict]:
    if not META_FILE.exists():
        return []
    return json.loads(META_FILE.read_text(encoding="utf-8"))


def write_meta(items: list[dict]) -> None:
    # 쓰는 도중 다른 요청이 읽으면 깨진 JSON을 받을 수 있어서, 임시 파일에 쓰고 원자적으로 바꿔치기한다.
    tmp_path = META_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(META_FILE)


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
    return {"ok": True}


@app.get("/api/recordings")
def list_recordings():
    return read_meta()


@app.get("/api/recordings/{rec_id}")
def get_recording(rec_id: str):
    items = {i["id"]: i for i in read_meta()}
    if rec_id not in items:
        raise HTTPException(404, "not found")
    entry = items[rec_id]
    txt_path = TRANSCRIPTS_DIR / f"{rec_id}.txt"
    summary_path = SUMMARIES_DIR / f"{rec_id}.txt"
    entry = dict(entry)
    entry["transcript"] = txt_path.read_text(encoding="utf-8") if txt_path.exists() else None
    entry["summary"] = summary_path.read_text(encoding="utf-8") if summary_path.exists() else None
    return entry


MAX_ATTEMPTS = 3


def process_recording(rec_id: str, audio_path: Path, attempt: int = 1) -> None:
    entry = {"id": rec_id, "created_at": _created_at(rec_id), "status": "transcribing"}
    try:
        wav_path = to_wav(audio_path)
        segments, _ = whisper_model.transcribe(str(wav_path), language="ko")
        segments = list(segments)

        if diarization_pipeline is not None:
            transcript = diarized_transcript(wav_path, segments)
        else:
            transcript = " ".join(seg.text.strip() for seg in segments).strip()

        (TRANSCRIPTS_DIR / f"{rec_id}.txt").write_text(transcript, encoding="utf-8")

        entry["status"] = "summarizing"
        upsert_meta(entry)

        summary = summarize(transcript) if transcript else None
        if summary:
            (SUMMARIES_DIR / f"{rec_id}.txt").write_text(summary, encoding="utf-8")

        entry["status"] = "done"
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


def _created_at(rec_id: str) -> str:
    items = {i["id"]: i for i in read_meta()}
    return items[rec_id]["created_at"]


def find_audio_path(rec_id: str) -> Path | None:
    for p in RECORDINGS_DIR.glob(f"{rec_id}.*"):
        if not p.name.endswith(".16k.wav"):
            return p
    return None


@app.post("/api/recordings")
def create_recording(background_tasks: BackgroundTasks, audio: UploadFile = File(...)):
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
    }
    upsert_meta(entry)

    background_tasks.add_task(process_recording, rec_id, audio_path)

    return {"id": rec_id, "status": "transcribing"}


@app.post("/api/recordings/partial")
def transcribe_partial(
    audio: UploadFile = File(...),
    model: str = Form("preview"),
    tail_seconds: float = Form(6.0),
):
    suffix = ".webm"
    if audio.content_type and "mp4" in audio.content_type:
        suffix = ".mp4"

    chosen_model = whisper_model if model == "final" else preview_model

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"partial{suffix}"
        src.write_bytes(audio.file.read())
        try:
            clip_path = tail_wav(to_wav(src), tail_seconds=max(1.0, tail_seconds))
            segments, _ = chosen_model.transcribe(str(clip_path), language="ko")
            text = " ".join(s.text.strip() for s in segments).strip()
        except Exception as e:
            print(f"[voice-notes] 실시간 미리보기 전사 실패: {e}")
            return {"text": ""}

    return {"text": text}


@app.post("/api/recordings/{rec_id}/retry")
def retry_recording(rec_id: str, background_tasks: BackgroundTasks):
    items = {i["id"]: i for i in read_meta()}
    if rec_id not in items:
        raise HTTPException(404, "not found")
    audio_path = find_audio_path(rec_id)
    if audio_path is None:
        raise HTTPException(404, "원본 음성 파일을 찾을 수 없어요")

    entry = {"id": rec_id, "created_at": items[rec_id]["created_at"], "status": "transcribing"}
    upsert_meta(entry)
    background_tasks.add_task(process_recording, rec_id, audio_path)

    return {"id": rec_id, "status": "transcribing"}


app.mount("/", StaticFiles(directory="/app/public", html=True), name="public")
