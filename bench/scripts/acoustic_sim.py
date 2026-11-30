"""파일 음성을 "노트북 스피커 → 방 → 노트북 마이크"를 거친 것처럼 바꾼다 (시험 세트용 흉내).

실제로 스피커로 틀어 녹음할 수 없을 때 쓴다. 크기는 실제로 스피커 재생을 마이크로 받았던 녹음의 측정값
(영상 소리 RMS 0.0015~0.0035, 조용할 때 잡음 0.0015)에 맞춘다. 흉내일 뿐이라 실제와 똑같지는 않다.

1) 스피커: 200Hz 아래와 7kHz 위를 깎는다 (2차 Butterworth)
2) 방 울림: 지수적으로 줄어드는 잡음으로 만든 울림(RT60 0.4초)을 직접음 대비 0.5배 크기로 섞는다
3) 크기와 잡음: 말소리 구간 RMS를 0.0025로 맞추고 분홍 잡음을 RMS 0.0015로 깐다
난수는 고정해서 늘 같은 결과가 나온다.

사용법: python acoustic_sim.py <입력 wav> <출력 wav> [잡음 RMS=0.0015]
"""
import sys

import numpy as np
import soundfile as sf
from scipy.signal import butter, fftconvolve, sosfilt

SR = 16000
RT60 = 0.4
REVERB_RATIO = 0.5
SPEECH_RMS = 0.0025
NOISE_RMS = 0.0015


def speech_rms(x: np.ndarray) -> float:
    # 100ms 단위 RMS 중 위쪽 절반(말소리 구간)의 평균 크기
    n = len(x) // 1600
    r = np.sqrt(np.mean(x[: n * 1600].reshape(n, 1600) ** 2, axis=1))
    return float(np.sqrt(np.mean(r[r >= np.median(r)] ** 2)))


def pink(n: int, rng) -> np.ndarray:
    f = np.fft.rfftfreq(n, 1 / SR)
    spec = (rng.standard_normal(len(f)) + 1j * rng.standard_normal(len(f))) / np.sqrt(np.maximum(f, 20))
    x = np.fft.irfft(spec, n)
    return x / np.sqrt(np.mean(x ** 2))


def simulate(x: np.ndarray, seed: int = 7, noise_rms: float = NOISE_RMS) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = sosfilt(butter(2, [200, 7000], btype="band", fs=SR, output="sos"), x)
    t = np.arange(int(RT60 * SR)) / SR
    ir = rng.standard_normal(len(t)) * 10 ** (-3 * t / RT60)  # RT60 동안 60dB 줄어든다
    ir[: int(0.005 * SR)] = 0  # 직접음 바로 뒤 5ms는 비운다 (첫 반사까지의 시간)
    wet = fftconvolve(x, ir)[: len(x)]
    wet *= REVERB_RATIO * speech_rms(x) / max(speech_rms(wet), 1e-9)
    y = x + wet
    y *= SPEECH_RMS / speech_rms(y)
    return (y + pink(len(y), rng) * noise_rms).astype(np.float32)


if __name__ == "__main__":
    x, sr = sf.read(sys.argv[1], dtype="float32")
    assert sr == SR, sr
    y = simulate(x, noise_rms=float(sys.argv[3]) if len(sys.argv) > 3 else NOISE_RMS)
    sf.write(sys.argv[2], y, SR, subtype="FLOAT")
    n = len(y) // SR
    r = np.sqrt(np.mean(y[: n * SR].reshape(n, SR) ** 2, axis=1))
    print(f"{sys.argv[2]}: 1초 RMS 하위10% {np.percentile(r, 10):.4f} / 중앙 {np.median(r):.4f} / 상위10% {np.percentile(r, 90):.4f}")
