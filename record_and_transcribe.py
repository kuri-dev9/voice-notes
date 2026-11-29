#!/usr/bin/env python3
"""대화를 마이크로 녹음하고 Whisper로 텍스트로 변환합니다."""

import datetime
import queue
import sys
from pathlib import Path

import mlx_whisper
import numpy as np
import sounddevice as sd
import soundfile as sf

SAMPLE_RATE = 16000
MODEL = "mlx-community/whisper-large-v3-turbo"

BASE_DIR = Path(__file__).parent
RECORDINGS_DIR = BASE_DIR / "recordings"
TRANSCRIPTS_DIR = BASE_DIR / "transcripts"


def record() -> Path:
    RECORDINGS_DIR.mkdir(exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    wav_path = RECORDINGS_DIR / f"{timestamp}.wav"

    q: queue.Queue[np.ndarray] = queue.Queue()

    def callback(indata, frames, time, status):
        if status:
            print(status, file=sys.stderr)
        q.put(indata.copy())

    print("녹음을 시작합니다. 멈추려면 Enter를 누르세요...")
    chunks: list[np.ndarray] = []
    with sd.InputStream(
        samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=callback
    ):
        input()
        while not q.empty():
            chunks.append(q.get())

    if not chunks:
        print("녹음된 오디오가 없습니다.", file=sys.stderr)
        sys.exit(1)

    audio = np.concatenate(chunks, axis=0)
    sf.write(wav_path, audio, SAMPLE_RATE)
    print(f"녹음 저장: {wav_path}")
    return wav_path


def transcribe(wav_path: Path) -> Path:
    TRANSCRIPTS_DIR.mkdir(exist_ok=True)
    print("텍스트로 변환 중... (모델을 처음 쓰는 경우 다운로드 때문에 시간이 걸릴 수 있어요)")
    result = mlx_whisper.transcribe(str(wav_path), path_or_hf_repo=MODEL, language="ko")

    txt_path = TRANSCRIPTS_DIR / f"{wav_path.stem}.txt"
    txt_path.write_text(result["text"].strip() + "\n", encoding="utf-8")
    print(f"전사 저장: {txt_path}")
    return txt_path


def main():
    wav_path = record()
    txt_path = transcribe(wav_path)
    print("\n----- 전사 결과 -----")
    print(txt_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
