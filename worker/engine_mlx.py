"""맥의 Whisper (mlx-whisper, Apple GPU). 하는 일은 worker/engine.py에"""
import os

import mlx.core as mx
import mlx_whisper
import numpy as np
from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
from mlx_whisper.tokenizer import get_tokenizer
from mlx_whisper.transcribe import ModelHolder
from mlx_whisper.whisper import Whisper

from worker import cancel

MODEL = os.environ.get("WORKER_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
_decode = Whisper.decode


def _decode_checked(self, *args, **kw):
    cancel.check()
    return _decode(self, *args, **kw)


Whisper.decode = _decode_checked


def load() -> None:
    transcribe(np.zeros(16000, dtype=np.float32), language="ko")


def transcribe(audio: np.ndarray, **opts) -> dict:
    return mlx_whisper.transcribe(audio, path_or_hf_repo=MODEL, **opts)


def tokenizer():
    return get_tokenizer(True, num_languages=100, language="ko", task="transcribe")


def lang_probs(audio: np.ndarray) -> dict[str, float]:
    model = ModelHolder.get_model(MODEL, mx.float16)
    mel = pad_or_trim(log_mel_spectrogram(audio, n_mels=model.dims.n_mels), N_FRAMES, axis=-2).astype(mx.float16)
    return model.detect_language(mel)[1]


def info() -> dict:
    return {"model": MODEL}
