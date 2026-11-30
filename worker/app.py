"""voice-notes 추론 워커 (macOS 네이티브 실행, Apple Silicon GPU 사용).

Docker 컨테이너는 Mac GPU(Metal)에 접근할 수 없어서, 모델 추론만 이 프로세스가 맡는다.
상태를 저장하지 않는다: 오디오를 받아 결과만 돌려준다. 저장/재시도/요약은 웹 서버(컨테이너) 몫.
"""
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import mlx_whisper
import numpy as np
import soundfile as sf
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

from worker import diarize as dz

MODEL = os.environ.get("WORKER_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
MODELS_DIR = Path(__file__).resolve().parent.parent / "data" / "worker" / "models"

app = FastAPI(title="voice-notes-worker")

# GPU는 하나라 추론은 한 번에 하나씩만 돌린다. MLX는 GPU 스트림이 스레드별로 잡히므로
# 모델 로드와 추론을 모두 같은 전용 스레드에서 실행한다 (이 executor가 곧 작업 큐).
gpu = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gpu")
ready = False


def _warmup() -> None:
    # 첫 요청이 모델 다운로드/로드를 떠안지 않도록 기동 시 미리 올려둔다.
    mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=MODEL, language="ko")
    dz.load_encoder(str(MODELS_DIR / "ecapa"))


@app.on_event("startup")
def startup() -> None:
    global ready
    gpu.submit(_warmup).result()
    ready = True


def load_audio(src: Path) -> np.ndarray:
    wav = src.with_suffix(".16k.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)],
        check=True, capture_output=True,
    )
    audio, _ = sf.read(str(wav), dtype="float32")
    return audio


def _run(audio: np.ndarray, language: str, initial_prompt: str, word_timestamps: bool,
         diarize: bool, num_speakers: int, spk_threshold: float) -> dict:
    t0 = time.perf_counter()
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=MODEL,
        language=language,
        initial_prompt=initial_prompt or None,
        word_timestamps=word_timestamps or diarize,
        condition_on_previous_text=False,  # 한 번 틀리면 같은 문장을 반복하는 환각이 번지는 걸 막는다
        hallucination_silence_threshold=2.0 if (word_timestamps or diarize) else None,
    )
    stt_sec = time.perf_counter() - t0

    segments = [
        {
            "start": round(s["start"], 3),
            "end": round(s["end"], 3),
            "text": s["text"].strip(),
            "words": [
                {"start": round(w["start"], 3), "end": round(w["end"], 3), "word": w["word"]}
                for w in s.get("words", [])
            ],
        }
        for s in result["segments"]
    ]
    out = {"text": result["text"].strip(), "segments": segments, "timing": {"stt": round(stt_sec, 3)}}
    if diarize:
        t1 = time.perf_counter()
        out["lines"] = dz.diarize(audio, segments, num_speakers, spk_threshold or None)
        out["speakers"] = len({ln["speaker"] for ln in out["lines"]})
        out["timing"]["diarize"] = round(time.perf_counter() - t1, 3)
    return out


@app.get("/health")
def health():
    return {"ok": ready, "model": MODEL, "diarization": "ecapa", "device": dz.device()}


@app.post("/transcribe")
def transcribe(
    audio: UploadFile = File(...),
    language: str = Form("ko"),
    initial_prompt: str = Form(""),
    word_timestamps: bool = Form(False),
    diarize: bool = Form(False),
    num_speakers: int = Form(0),        # 0이면 자동 추정
    tail_seconds: float = Form(0.0),    # >0이면 끝부분만 전사 (실시간 미리보기용)
    spk_threshold: float = Form(0.0),   # 화자 군집 기준값 (0이면 기본값). 튜닝용
):
    if not ready:
        raise HTTPException(503, "모델 로딩 중")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / ("input" + Path(audio.filename or "").suffix)
        src.write_bytes(audio.file.read())
        try:
            samples = load_audio(src)
        except subprocess.CalledProcessError as e:
            raise HTTPException(400, f"오디오 변환 실패: {e.stderr.decode(errors='ignore')[-300:]}")
    if tail_seconds > 0:
        samples = samples[-int(tail_seconds * dz.SR):]

    started = time.perf_counter()
    out = gpu.submit(_run, samples, language, initial_prompt, word_timestamps, diarize, num_speakers, spk_threshold).result()
    out["duration"] = round(len(samples) / dz.SR, 3)
    out["elapsed"] = round(time.perf_counter() - started, 3)
    return out
