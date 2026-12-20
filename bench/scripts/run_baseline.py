"""기존 구성(faster-whisper, CPU int8)으로 시험 음성을 전사해 결과를 JSON으로 저장한다.

voice-notes 컨테이너 이미지 안에서 실행한다.
사용법: python run_baseline.py <testset 디렉터리> <출력 json> <모델명>
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

from faster_whisper import WhisperModel

testset, out, model_name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
model = WhisperModel(model_name, device="cpu", compute_type="int8")


def run(path: Path) -> tuple[str, float]:
    started = time.perf_counter()
    segments, _ = model.transcribe(str(path), language="ko")
    text = " ".join(s.text.strip() for s in segments).strip()
    return text, time.perf_counter() - started


run(next((testset / "utt").glob("*.wav")))  # 워밍업

utt = {}
for wav in sorted((testset / "utt").glob("*.wav")):
    text, sec = run(wav)
    utt[wav.stem] = {"text": text, "elapsed": round(sec, 3)}
conv_text, conv_sec = run(testset / "conv.wav")

out.write_text(json.dumps({"utt": utt, "conv": {"text": conv_text, "elapsed": round(conv_sec, 3)}},
                          ensure_ascii=False, indent=1), encoding="utf-8")
print(f"{model_name}: utt 합계 {sum(u['elapsed'] for u in utt.values()):.1f}초, conv {conv_sec:.1f}초")
