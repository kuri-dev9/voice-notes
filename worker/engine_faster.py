"""Windows의 Whisper (faster-whisper = CTranslate2). NVIDIA GPU가 되면 GPU로, 아니면 CPU(int8)로 한다. 하는 일은 worker/engine.py에

무엇을 쓸지는 설치할 때 정해 data/worker/engine.json에 적어 둔다: {"model": large-v3-turbo|small|base|tiny, "device": cuda|cpu, "why": GPU를 못 쓴 까닭}
.env의 WORKER_WHISPER_MODEL, WORKER_DEVICE가 있으면 그것이 먼저다. 모델은 data/worker/models/whisper/<이름>/ (install.ps1이 받는다).
GPU용 라이브러리가 빠졌으면 예외가 아니라 프로그램이 통째로 죽을 수 있다. 그래서 올리기 전에 gpu.trying에 횟수를 남기고, 두 번 이어서 남아 있으면 CPU로 한다 (한 번은 켜는 도중 전원이 꺼진 것일 수 있다).
"""
import json
import os
import site
import sys
import time
from pathlib import Path

import numpy as np

from worker import cancel
from worker.paths import native

N_SAMPLES = 480000
DATA = Path(__file__).resolve().parent.parent / "data" / "worker"
MODELS, CONF, TRYING = DATA / "models" / "whisper", DATA / "engine.json", DATA / "gpu.trying"
SMALL = ("small", "base", "tiny")   # CPU로 할 때 있는 것 가운데 앞의 것
BEAM = int(os.environ.get("WORKER_BEAM", "1"))  # 맥(mlx-whisper)과 같이 1. 올리면 조금 정확하고 그만큼 느리다
WARM = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)

_model = None
_using = {"model": "", "device": "", "why": None}


def _conf() -> dict:
    try:
        d = json.loads(CONF.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep(**new) -> None:
    CONF.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONF.with_suffix(".tmp")
    tmp.write_text(json.dumps({**_conf(), **new}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CONF)


def has(name: str) -> bool:
    return bool(name) and all((MODELS / name / f).exists() for f in ("model.bin", "config.json", "tokenizer.json"))


def plan(conf: dict, env: dict, crashed: bool) -> list[tuple[str, str, str]]:
    """해 볼 순서 [(모델, cuda|cpu, 계산 방식)]"""
    want = env.get("WORKER_WHISPER_MODEL") or ""
    want = conf.get("model") or "small" if not want or want.startswith("mlx-community/") else want
    device = env.get("WORKER_DEVICE") or conf.get("device") or "cpu"
    out = []
    if device == "cuda" and has(want) and not crashed:
        out += [(want, "cuda", x) for x in ("float16", "int8_float16", "int8_float32")]
    # GPU에 맞춘 큰 모델은 CPU로 하면 너무 느리다: 작은 것이 있으면 그것을 먼저
    cpu = [want, *SMALL] if device == "cpu" else [*SMALL, want]
    return out + [(m, "cpu", "int8") for m in dict.fromkeys(cpu) if has(m)]


def _find_cuda() -> None:
    """pip로 깐 NVIDIA 라이브러리(nvidia/*/bin)를 찾을 수 있게 PATH 앞에 둔다"""
    if sys.platform == "win32":
        dirs = [str(p) for s in site.getsitepackages() for p in Path(s).glob("nvidia/*/bin")]
        os.environ["PATH"] = os.pathsep.join([*dirs, os.environ.get("PATH", "")])
        for d in dirs:
            os.add_dll_directory(d)


def _open(name: str, device: str, kind: str):
    from faster_whisper import WhisperModel

    class Checked(WhisperModel):
        def encode(self, features):
            cancel.check()  # 30초 창마다
            return super().encode(features)
    cores = os.cpu_count() or 4
    m = Checked(native(MODELS / name), device=device, compute_type=kind, local_files_only=True,
                cpu_threads=int(os.environ.get("WORKER_CPU_THREADS") or max(2, min(12, cores // 2 if cores > 4 else cores))))
    noise = (np.random.default_rng(0).standard_normal(16000) * 0.01).astype(np.float32)
    list(m.transcribe(noise, language="ko", beam_size=1, temperature=0.0, word_timestamps=True, vad_filter=False)[0])  # 라이브러리가 빠졌으면 여기서 드러난다
    return m


def load() -> None:
    global _model
    _find_cuda()
    conf = _conf()
    try:
        tried = int(TRYING.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tried = 0
    crashed = tried >= 2
    why = None
    if crashed:
        why = "그래픽카드로 켜다가 멈춰서 CPU로 해요"
    todo = plan(conf, os.environ, crashed)
    if not todo:
        raise RuntimeError("Whisper 모델이 없어요. 설치 명령을 다시 실행해 주세요")
    for name, device, kind in todo:
        t0 = time.perf_counter()
        try:
            if device == "cuda":
                TRYING.parent.mkdir(parents=True, exist_ok=True)
                TRYING.write_text(str(tried + 1), encoding="utf-8")
            _model = _open(name, device, kind)
        except (RuntimeError, ValueError, OSError) as e:
            print(f"[worker] Whisper {name} ({device}, {kind}) 안 됨: {e}", flush=True)
            why = "그래픽카드를 쓰지 못해 CPU로 해요" if device == "cuda" else why
            continue
        finally:
            if device == "cuda":
                TRYING.unlink(missing_ok=True)
        _using.update(model=name, device=device, why=why if device == "cpu" else None)
        if crashed:  # 다시 설치하거나 고칠 때까지 GPU를 또 시험하다 죽지 않게
            _keep(device="cpu", why=why)
            TRYING.unlink(missing_ok=True)
        _using["why"] = _using["why"] or (conf.get("why") if device == "cpu" else None)
        print(f"[worker] Whisper {name} ({device}, {kind}) {time.perf_counter() - t0:.1f}초에 올림", flush=True)
        return
    raise RuntimeError("Whisper를 켜지 못했어요")


def transcribe(audio: np.ndarray, language: str | None = None, word_timestamps: bool = False, initial_prompt: str | None = None, temperature=WARM,
               condition_on_previous_text: bool = False, hallucination_silence_threshold: float | None = None) -> dict:
    if len(audio) < 400:  # 창 하나도 안 되는 소리
        return {"text": "", "segments": [], "language": language}
    found, about = _model.transcribe(
        np.ascontiguousarray(audio, dtype=np.float32), language=language, word_timestamps=word_timestamps, initial_prompt=initial_prompt or None,
        temperature=list(temperature) if isinstance(temperature, (tuple, list)) else temperature, beam_size=BEAM, best_of=5,
        condition_on_previous_text=condition_on_previous_text, hallucination_silence_threshold=hallucination_silence_threshold, vad_filter=False)
    out = []
    for s in found:  # 하나씩 꺼낼 때 계산한다
        cancel.check()
        seg = {"start": float(s.start), "end": float(s.end), "text": s.text, "avg_logprob": float(s.avg_logprob), "compression_ratio": float(s.compression_ratio),
               "no_speech_prob": float(s.no_speech_prob), "temperature": s.temperature}
        if word_timestamps:
            seg["words"] = [{"start": float(w.start), "end": float(w.end), "word": w.word, "probability": float(w.probability)} for w in s.words or []]
        out.append(seg)
    return {"text": "".join(s["text"] for s in out), "segments": out, "language": about.language}


def tokenizer():
    from faster_whisper.tokenizer import Tokenizer
    return Tokenizer(_model.hf_tokenizer, _model.model.is_multilingual, task="transcribe", language="ko")


def lang_probs(audio: np.ndarray) -> dict[str, float]:
    return dict(_model.detect_language(np.ascontiguousarray(audio, dtype=np.float32))[2])


def info() -> dict:
    return {"model": f"faster-whisper-{_using['model']}" if _using["model"] else "", "whisper_device": _using["device"], "why": _using["why"]}


if __name__ == "__main__":  # 설치할 때 GPU가 되는지 본다 (install.ps1). 끝난 값 0: GPU로 됨
    load()
    print(json.dumps(info(), ensure_ascii=False))
    sys.exit(0 if _using["device"] == "cuda" else 3)
