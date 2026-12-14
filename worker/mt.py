"""초벌 번역용 CPU 번역 모델 (CTranslate2 int8). 실시간 번역 녹음에서 말하는 도중의 회색 문장을 흐리게 미리 번역하는 데만 쓴다
(확정 번역은 웹 서버가 Ollama gemma4로 한다). GPU를 쓰지 않아 실시간 받아쓰기와 다투지 않는다.

WORKER_DRAFT_MT: nllb600m(기본, NLLB-200 distilled 600M, CC-BY-NC 4.0 비상업용) | m2m418m(M2M100 418M, MIT) | off
모델은 bench/scripts/mt_convert.py가 data/worker/models/mt/에 받아 바꿔 둔다 (nllb-600m, m2m-418m).
31문장 비교(bench/results/translate/mt_bench.json): NLLB 600M 0.31초·chrF 49, M2M 418M 0.35초·chrF 40 (gemma4 0.93초·71)
"""
import os
import re
import threading
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "data" / "worker" / "models" / "mt"
NAME = os.environ.get("WORKER_DRAFT_MT", "nllb600m").lower()
DIRS = {"nllb600m": "nllb-600m", "m2m418m": "m2m-418m"}
THREADS = int(os.environ.get("WORKER_DRAFT_MT_THREADS", "4"))
NLLB_CODES = {"ko": "kor_Hang", "en": "eng_Latn", "ja": "jpn_Jpan", "zh": "zho_Hans"}

_lock = threading.Lock()
_model = None


def available() -> bool:
    return NAME in DIRS and (MODELS_DIR / DIRS[NAME] / "model.bin").exists()


def _load():
    global _model
    with _lock:
        if _model is None:
            import ctranslate2
            path = str(MODELS_DIR / DIRS[NAME])
            if NAME.startswith("m2m"):
                from transformers import M2M100Tokenizer as Tok
            else:
                from transformers import AutoTokenizer as Tok
            _model = (ctranslate2.Translator(path, device="cpu", compute_type="int8", intra_threads=THREADS),
                      Tok.from_pretrained(path))
    return _model


def translate(text: str, src: str, dst: str) -> str:
    """text를 src → dst로. 작은 모델은 여러 문장을 한 번에 주면 뒤 문장을 빠뜨려서 문장마다 나눠 한 번에(batch) 번역한다"""
    tr, tok = _load()
    # 일본어 문장 끝(。？！)은 뒤에 띄어쓰기가 없다
    parts = [p.strip() for p in re.split(r"(?<=[.?!])\s+|(?<=[。？！])", text.strip()) if p.strip()]
    if not parts:
        return ""
    if NAME.startswith("nllb"):
        tok.src_lang, prefix = NLLB_CODES[src], [NLLB_CODES[dst]]
    else:
        tok.src_lang, prefix = src, [tok.get_lang_token(dst)]
    tokens = [tok.convert_ids_to_tokens(tok.encode(p)) for p in parts]
    res = tr.translate_batch(tokens, target_prefix=[prefix] * len(parts), beam_size=2, max_decoding_length=200)
    return " ".join(tok.decode(tok.convert_tokens_to_ids(r.hypotheses[0][1:]), skip_special_tokens=True).strip()
                    for r in res).strip()
