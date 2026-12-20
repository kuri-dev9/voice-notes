"""Zipformer 스트리밍 모델로 wav 하나를 100ms씩 넣으며 전사해 {"text": ...} json으로 저장한다.
사용법: python zipformer_file.py <모델 디렉터리> <변형(chunk-16 등, 없으면 "")> <wav> <출력 json>
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
from pathlib import Path

import sherpa_onnx
import soundfile as sf

model_dir, variant, wav, out = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])
f = lambda n: str(sorted(model_dir.glob(f"{n}*{variant}*.onnx"))[0])
rec = sherpa_onnx.OnlineRecognizer.from_transducer(
    tokens=str(model_dir / "tokens.txt"), encoder=f("encoder"), decoder=f("decoder"), joiner=f("joiner"),
    num_threads=1, sample_rate=16000, feature_dim=80, decoding_method="modified_beam_search", max_active_paths=8,
    enable_endpoint_detection=True, rule1_min_trailing_silence=1.0, rule2_min_trailing_silence=0.6,
)
audio, sr = sf.read(wav, dtype="float32")
s = rec.create_stream()
texts = []
for i in range(0, len(audio), 1600):
    s.accept_waveform(sr, audio[i:i + 1600])
    while rec.is_ready(s):
        rec.decode_stream(s)
    if rec.is_endpoint(s):  # 발화가 끝나면 결과를 확정하고 다음 발화로
        if rec.get_result(s).strip():
            texts.append(rec.get_result(s).strip())
        rec.reset(s)
s.accept_waveform(sr, [0.0] * 12800)
s.input_finished()
while rec.is_ready(s):
    rec.decode_stream(s)
if rec.get_result(s).strip():
    texts.append(rec.get_result(s).strip())
out.write_text(json.dumps({"text": " ".join(texts), "utterances": texts}, ensure_ascii=False, indent=1), encoding="utf-8")
print(" / ".join(texts[:6]))
