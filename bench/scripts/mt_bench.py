"""CPU 번역 모델(CTranslate2 int8) 비교: 한·영 시험 대화 31줄을 한 줄씩 번역해 지연과 품질(chrF, 정답 번역 대비)을 잰다.
gemma4(Ollama)도 같은 줄로 재서 나란히 둔다. --whisper면 번역을 계속 돌리면서 워커 Whisper 받아쓰기 시간이 바뀌는지도 잰다.

사용법: python mt_bench.py <출력.json> [모델 이름...] [--gemma] [--whisper] [--threads 4]
모델은 mt_convert.py가 data/worker/models/mt/<이름>에 둔 것. 정답 번역: bench/scripts/mt_refs.json
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import io
import json
import re
import statistics
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path

import ctranslate2
import numpy as np
import sacrebleu
import soundfile as sf
from transformers import AutoTokenizer

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MT_DIR = ROOT / "data" / "worker" / "models" / "mt"
argv = sys.argv[1:]


def flag(name):
    if name in argv:
        argv.remove(name)
        return True
    return False


def opt(name, default):
    if name in argv:
        i = argv.index(name)
        v = argv[i + 1]
        del argv[i:i + 2]
        return type(default)(v)
    return default


use_gemma, use_whisper, threads = flag("--gemma"), flag("--whisper"), opt("--threads", 4)
out_path, names = Path(argv[0]), argv[1:]
turns = json.loads((ROOT / "bench" / "results" / "translate" / "mixed.json").read_text(encoding="utf-8"))
refs = json.loads((HERE / "mt_refs.json").read_text(encoding="utf-8"))
NLLB = {"ko": "kor_Hang", "en": "eng_Latn"}


class CT2:
    def __init__(self, name):
        self.name = name
        self.dir = MT_DIR / name
        self.tr = ctranslate2.Translator(str(self.dir), device="cpu", compute_type="int8", intra_threads=threads)
        if name.startswith("opus"):
            from transformers import MarianTokenizer as Tok
        elif name.startswith("m2m"):
            from transformers import M2M100Tokenizer as Tok
        else:
            Tok = AutoTokenizer
        self.tok = Tok.from_pretrained(str(self.dir))

    def translate(self, text, src, dst):
        # 작은 번역 모델은 여러 문장을 한 번에 주면 뒤 문장을 빠뜨린다(NLLB). 문장마다 나눠 한 번에(batch) 번역한다
        parts = [p for p in re.split(r"(?<=[.?!。])\s+", text.strip()) if p]
        return " ".join(self._batch(parts, src, dst))

    def _batch(self, texts, src, dst):
        if self.name.startswith("nllb"):
            self.tok.src_lang = NLLB[src]
            prefix = [NLLB[dst]]
        elif self.name.startswith("m2m"):
            self.tok.src_lang = src
            prefix = [self.tok.lang_code_to_token[dst]] if hasattr(self.tok, "lang_code_to_token") else [f"__{dst}__"]
        else:
            prefix = None
            if self.name == "opus-en-ko":  # 여러 대상 언어 모델이라 대상 언어 표시가 필요하다
                texts = [">>kor<< " + t for t in texts]
        tokens = [self.tok.convert_ids_to_tokens(self.tok.encode(t)) for t in texts]
        res = self.tr.translate_batch(tokens, target_prefix=[prefix] * len(texts) if prefix else None, beam_size=2,
                                      max_decoding_length=200)
        outs = []
        for r in res:
            out = r.hypotheses[0][len(prefix):] if prefix else r.hypotheses[0]
            outs.append(self.tok.decode(self.tok.convert_tokens_to_ids(out), skip_special_tokens=True).strip())
        return outs


class Pair:
    """방향마다 다른 모델 (opus-mt: ko→en, en→ko 따로)"""
    def __init__(self, ko_en, en_ko):
        self.name = "opus-mt"
        self.m = {"ko": CT2(ko_en), "en": CT2(en_ko)}

    def translate(self, text, src, dst):
        return self.m[src].translate(text, src, dst)


class Gemma:
    name = "gemma4:12b"
    SYSTEM = ("You are a live interpreter for a face-to-face conversation between Korean and English speakers. "
              "Translate the utterance from {s} into {d}. Output only the translation.")

    def translate(self, text, src, dst):
        names = {"ko": "Korean", "en": "English"}
        body = json.dumps({"model": "gemma4:12b", "stream": False, "think": False, "keep_alive": "2m",
                           "options": {"temperature": 0.2, "num_predict": 256},
                           "messages": [{"role": "system", "content": self.SYSTEM.format(s=names[src], d=names[dst])},
                                        {"role": "user", "content": text}]}).encode()
        r = json.load(urllib.request.urlopen(urllib.request.Request(
            "http://127.0.0.1:11434/api/chat", body, {"Content-Type": "application/json"}), timeout=120))
        return r["message"]["content"].strip()


def run(model):
    other = {"ko": "en", "en": "ko"}
    model.translate(turns[0]["text"], "ko", "en")  # 데우기
    outs, secs = [], []
    for t in turns:
        t0 = time.perf_counter()
        outs.append(model.translate(t["text"], t["lang"], other[t["lang"]]))
        secs.append(time.perf_counter() - t0)
    by = {}
    for lang in ("ko", "en"):
        idx = [i for i, t in enumerate(turns) if t["lang"] == lang]
        by[f"chrf_{lang}2{other[lang]}"] = round(sacrebleu.corpus_chrf([outs[i] for i in idx], [[refs[i] for i in idx]]).score, 1)
    return {"model": model.name, "ms_median": round(1000 * statistics.median(secs)), "ms_p90": round(1000 * float(np.percentile(secs, 90))),
            "ms_max": round(1000 * max(secs)), **by,
            "chrf_all": round(sacrebleu.corpus_chrf(outs, [refs]).score, 1), "outputs": outs}


def wav_bytes(x):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def whisper_times(n=12):
    """실시간 틱과 같은 조건(8초 버퍼, priority=live)으로 워커 받아쓰기를 n번 부른 응답 시간(초)"""
    a, _ = sf.read(str(ROOT / "bench" / "results" / "translate" / "mixed.wav"), dtype="float32")
    data = wav_bytes(a[16000 * 10:16000 * 18])
    boundary = "----vnbench"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"b.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n").encode() + data + (
        f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"priority\"\r\n\r\nlive"
        f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"word_timestamps\"\r\n\r\ntrue\r\n--{boundary}--\r\n").encode()
    out = []
    for _ in range(n):
        t0 = time.perf_counter()
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8096/transcribe", body,
                                                      {"Content-Type": f"multipart/form-data; boundary={boundary}"}), timeout=60).read()
        out.append(time.perf_counter() - t0)
    return out


report = {"threads": threads, "results": [], "sources": [t["text"] for t in turns], "refs": refs}
models = []
for n in names:
    if n == "opus-mt":
        models.append(Pair("opus-ko-en", "opus-en-ko"))
    else:
        models.append(CT2(n))
if use_gemma:
    models.append(Gemma())
for m in models:
    r = run(m)
    report["results"].append(r)
    print({k: v for k, v in r.items() if k != "outputs"}, flush=True)

if use_whisper:
    alone = whisper_times()
    w = {"whisper_alone_median": round(statistics.median(alone), 3)}
    for m in models:
        stop = threading.Event()

        def loop():
            i = 0
            while not stop.is_set():
                t = turns[i % len(turns)]
                m.translate(t["text"], t["lang"], "en" if t["lang"] == "ko" else "ko")
                i += 1

        th = threading.Thread(target=loop)
        th.start()
        time.sleep(1)
        busy = whisper_times()
        stop.set(); th.join()
        w[f"whisper_with_{m.name}_median"] = round(statistics.median(busy), 3)
    report["whisper"] = w
    print(w, flush=True)
out_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print("DONE", flush=True)
