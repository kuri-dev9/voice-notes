"""받아쓰기 전에 잡음을 줄이면 나아지는지 시험한다 (시험만, 제품에는 넣지 않음).

방법: 스펙트럼 차감. 주파수 칸마다 잡음 크기를 "그 칸 크기의 하위 10%"로 추정하고, 그 ALPHA배를 빼되
원래 크기의 FLOOR배 아래로는 내리지 않는다 (음악 잡음 줄이기). 32ms 창, 8ms 간격.
흉내 낸 세트(잡음 0.0008 / 0.0015)와 파일 그대로를 각각 원본·잡음 줄인 것으로 정밀 처리해 CER(자막 기준)과
화자 수를 비교한다.

사용법: python denoise_test.py <이름,...>
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import io
import json
import re
import sys
from pathlib import Path

import jiwer
import numpy as np
import requests
import soundfile as sf
from scipy.signal import istft, stft

SR = 16000
ALPHA, FLOOR = 1.5, 0.08
R = Path(__file__).resolve().parents[1] / "results" / "acoustic"
W = "http://127.0.0.1:8096"
prompt = requests.get("http://127.0.0.1:8095/api/glossary").json()["prompt"]
norm = lambda s: re.sub(r"[^\w]|_", "", s.lower())


def denoise(x: np.ndarray) -> np.ndarray:
    f, t, Z = stft(x, SR, nperseg=512, noverlap=384)
    mag, ph = np.abs(Z), np.angle(Z)
    noise = np.percentile(mag, 10, axis=1, keepdims=True)
    clean = np.maximum(mag - ALPHA * noise, FLOOR * mag)
    _, y = istft(clean * np.exp(1j * ph), SR, nperseg=512, noverlap=384)
    y = y[: len(x)].astype(np.float32)
    return y * (np.sqrt(np.mean(x ** 2)) / max(np.sqrt(np.mean(y ** 2)), 1e-9))  # 전체 크기는 원래대로


def run(x: np.ndarray) -> dict:
    b = io.BytesIO()
    sf.write(b, x, SR, format="WAV", subtype="FLOAT")
    return requests.post(f"{W}/transcribe", files={"audio": ("a.wav", b.getvalue())},
                         data={"language": "ko", "diarize": "true", "initial_prompt": prompt}, timeout=900).json()


for name in sys.argv[1].split(","):
    ref = norm(" ".join(t["text"] for t in json.loads((R / f"{name}.ref.json").read_text(encoding="utf-8"))))
    for label, wav in (("파일", R / "clean" / f"{name}.wav"), ("잡음 0.0008", R / "mild" / f"{name}.wav"),
                       ("잡음 0.0015", R / f"{name}.wav")):
        x, _ = sf.read(str(wav), dtype="float32")
        for proc, y in (("원본", x), ("잡음 줄임", denoise(x))):
            r = run(y)
            print(json.dumps({"name": name, "set": label, "처리": proc,
                              "cer": round(jiwer.cer(ref, norm(r["text"])), 4) if ref else None,
                              "화자": r["speakers"], "묶음": len(r["voices"]), "힌트거부": r.get("prompt_rejected"),
                              "stt_sec": r["timing"]["stt"]}, ensure_ascii=False), flush=True)
