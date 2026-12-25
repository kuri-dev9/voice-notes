"""Whisper를 돌리는 것. 맥은 mlx-whisper(Apple GPU), Windows는 faster-whisper(NVIDIA GPU나 CPU). 둘은 같은 것을 준다.

N_SAMPLES            Whisper 창 하나의 샘플 수 (30초)
load()               모델을 올리고 한 번 돌려 본다 (GPU 스레드에서)
transcribe(audio, language, word_timestamps, initial_prompt, temperature, condition_on_previous_text, hallucination_silence_threshold)
                     {"text", "segments": [{"start", "end", "text", "avg_logprob", "compression_ratio", "no_speech_prob", "words": [{"start", "end", "word", "probability"}]}]}
lang_probs(audio)    {언어 코드: 확률}
tokenizer()          힌트 길이를 셀 것 (.encode(글))
info()               /health에 보일 것 {"model", ...}
30초 창을 풀 때마다 cancel.check()를 부른다.
"""
import os
import sys

if os.environ.get("WORKER_ENGINE", "faster" if sys.platform == "win32" else "mlx") == "faster":
    from worker.engine_faster import N_SAMPLES, info, lang_probs, load, tokenizer, transcribe  # noqa: F401
else:
    from worker.engine_mlx import N_SAMPLES, info, lang_probs, load, tokenizer, transcribe  # noqa: F401
