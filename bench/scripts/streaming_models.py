"""스트리밍 전용 한국어 모델(sherpa-onnx Zipformer)을 Whisper 시험셋으로 잰다.

오디오를 100ms씩 넣으며 디코딩해서(실제 스트리밍과 같은 방식) CER과 처리 속도/CPU를 기록한다.
사용법: python streaming_models.py <testset 디렉터리> <모델 디렉터리...>
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import re
import resource
import sys
import time
from pathlib import Path

import jiwer
import sherpa_onnx
import soundfile as sf

testset = Path(sys.argv[1])
SR = 16000
CHUNK = 1600  # 100ms


def norm(s):
    return re.sub(r"[^\w]|_", "", s)


def load(model_dir: Path, variant: str, threads: int):
    def f(name):
        cands = sorted(model_dir.glob(f"{name}*{variant}*.onnx")) or sorted(model_dir.glob(f"{name}*.onnx"))
        return str(cands[0])
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(model_dir / "tokens.txt"), encoder=f("encoder"), decoder=f("decoder"), joiner=f("joiner"),
        num_threads=threads, sample_rate=SR, feature_dim=80, decoding_method="modified_beam_search", max_active_paths=8,
    )


def run(rec, audio):
    s = rec.create_stream()
    first_text_at = None
    for i in range(0, len(audio), CHUNK):
        s.accept_waveform(SR, audio[i:i + CHUNK])
        while rec.is_ready(s):
            rec.decode_stream(s)
        if first_text_at is None and rec.get_result(s).strip():
            first_text_at = i / SR
    s.accept_waveform(SR, [0.0] * int(0.8 * SR))  # 끝부분이 나오도록 뒤에 무음을 붙인다
    s.input_finished()
    while rec.is_ready(s):
        rec.decode_stream(s)
    return rec.get_result(s).strip()


refs = json.loads((testset / "utt" / "refs.json").read_text(encoding="utf-8"))
utt_audio = {k: sf.read(str(testset / "utt" / f"{k}.wav"), dtype="float32")[0] for k in refs}
conv_turns = json.loads((testset / "hold7.json").read_text(encoding="utf-8"))
conv_audio = sf.read(str(testset / "hold7_noisy.wav"), dtype="float32")[0]
total_utt_sec = sum(len(a) for a in utt_audio.values()) / SR

for spec in sys.argv[2:]:
    model_dir, _, variant = spec.partition(":")
    for threads in (1, 2):
        rec = load(Path(model_dir), variant, threads)
        run(rec, utt_audio[next(iter(refs))])  # 워밍업
        cpu0, t0 = resource.getrusage(resource.RUSAGE_SELF), time.perf_counter()
        hyps = {k: run(rec, a) for k, a in utt_audio.items()}
        wall = time.perf_counter() - t0
        cpu1 = resource.getrusage(resource.RUSAGE_SELF)
        cpu = (cpu1.ru_utime - cpu0.ru_utime) + (cpu1.ru_stime - cpu0.ru_stime)
        cer = jiwer.cer([norm(refs[k]) for k in refs], [norm(hyps[k]) or "-" for k in refs])
        t1 = time.perf_counter()
        conv_hyp = run(rec, conv_audio)
        conv_wall = time.perf_counter() - t1
        conv_cer = jiwer.cer("".join(norm(t["text"]) for t in conv_turns), norm(conv_hyp) or "-")
        print(json.dumps({
            "model": f"{Path(model_dir).name}{':' + variant if variant else ''}", "threads": threads,
            "문장CER": round(cer, 4), "7인대화(소음)CER": round(conv_cer, 4),
            "RTF": round(wall / total_utt_sec, 4), "CPU코어사용(평균)": round(cpu / wall, 2),
            "예시": [(refs[k], hyps[k]) for k in list(refs)[:2]],
        }, ensure_ascii=False))
