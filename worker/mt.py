"""초벌 번역. 실시간 번역 녹음에서 말하는 도중의 회색 문장과 방금 확정된 발화를 흐리게 미리 번역하는 데만 쓴다
(확정 번역은 웹 서버가 Ollama gemma4로 한다).

WORKER_DRAFT_MT: apple(기본) | nllb600m(NLLB-200 distilled 600M, CC-BY-NC 4.0 비상업용) | m2m418m(M2M100 418M, MIT) | off
- apple: macOS에 든 번역. 도우미(apple_mt/translate.swift를 빌드한 data/worker/bin/apple_mt)를 하나 띄워 두고 한 문장씩 시킨다.
  도우미가 없거나, 그 언어쌍이 안 되거나, 오류·시간 초과일 때만 그 문장을 NLLB로 한다. NLLB(약 1.6GB)는 그때 처음 메모리에 올린다.
- nllb600m, m2m418m: CPU 번역 모델(CTranslate2 int8). 모델은 bench/scripts/mt_convert.py가 data/worker/models/mt/에 받아 바꿔 둔다 (nllb-600m, m2m-418m).
31문장 비교(bench/results/translate/mt_bench.json): NLLB 600M 0.31초·chrF 49, M2M 418M 0.35초·chrF 40 (gemma4 0.93초·71)
"""
import json
import os
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "data" / "worker" / "models" / "mt"
NAME = os.environ.get("WORKER_DRAFT_MT", "apple").lower()
DIRS = {"nllb600m": "nllb-600m", "m2m418m": "m2m-418m"}
FALLBACK = "nllb600m"    # apple이 안 될 때
BIN = Path(os.environ.get("WORKER_APPLE_MT_BIN", MODELS_DIR.parent.parent / "bin" / "apple_mt"))
APPLE_SEC = 4.0          # 한 문장을 이만큼 기다린다 (보통 0.2~0.5초, 언어쌍의 첫 문장은 1초쯤)
THREADS = int(os.environ.get("WORKER_DRAFT_MT_THREADS", "4"))
NLLB_CODES = {"ko": "kor_Hang", "en": "eng_Latn", "ja": "jpn_Jpan", "zh": "zho_Hans"}

_lock = threading.Lock()
_model = None


class Failed(RuntimeError):
    """이 문장은 번역하지 못했다 (다음 문장은 될 수 있다)"""


# ---------- Apple 번역 도우미 ----------
class _Apple:
    """도우미 프로세스 하나. 한 번에 한 문장씩 주고받는다. 워커가 어떻게 꺼지든 stdin이 닫혀 도우미도 끝난다"""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.out: queue.Queue = queue.Queue()
        self.seq = 0
        self.bad: dict[str, str] = {}   # 안 되는 언어쌍 → 까닭. 워커가 다시 켜질 때까지 묻지 않는다
        self.closed = False

    def _start(self) -> None:
        self.proc = subprocess.Popen([str(BIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, encoding="utf-8", bufsize=1)
        self.out = queue.Queue()

        def read(proc=self.proc, out=self.out):
            for ln in proc.stdout:
                try:
                    out.put(json.loads(ln))
                except ValueError:
                    pass
            out.put(None)  # 도우미가 끝났다
        threading.Thread(target=read, name="apple-mt", daemon=True).start()

    def _kill(self) -> None:
        p, self.proc = self.proc, None
        if p is not None:
            p.kill()
            p.wait()
            try:
                p.stdin.close()
            except OSError:  # 못 보낸 글이 남아 있었다
                pass

    def translate(self, text: str, src: str, dst: str) -> str:
        pair = f"{src}>{dst}"
        if not self.lock.acquire(timeout=APPLE_SEC):
            raise Failed("앞 문장이 밀려 있어요")  # 느린 것이지 안 되는 것이 아니다. NLLB까지 돌리면 더 밀린다
        try:
            if self.closed:
                raise Failed("워커가 꺼지는 중이에요")
            if pair in self.bad:
                raise RuntimeError(self.bad[pair])
            if self.proc is None or self.proc.poll() is not None:
                self._kill()
                self._start()
            self.seq += 1
            try:
                self.proc.stdin.write(json.dumps({"id": self.seq, "src": src, "dst": dst, "text": text}, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
                got = self.out.get(timeout=APPLE_SEC)
            except (OSError, queue.Empty) as e:
                self._kill()  # 늦은 답이 다음 문장에 섞이지 않게 새로 띄운다
                raise RuntimeError("시간 초과" if isinstance(e, queue.Empty) else f"도우미 오류: {e}") from e
            if got is None or got.get("id") != self.seq:
                self._kill()
                raise RuntimeError("도우미가 끝났어요")
            if "error" in got:
                if got.get("pair"):
                    self.bad[pair] = f"{pair} {got['error']}"
                raise RuntimeError(got["error"])
            return got["text"].strip()
        finally:
            self.lock.release()

    def close(self) -> None:
        self.closed = True
        self._kill()


_apple = _Apple()
close = _apple.close
_used = {"name": None, "note": None}   # 마지막으로 쓴 것과, 애플 대신 다른 것을 쓴 까닭


def _has_model(name: str) -> bool:
    return name in DIRS and (MODELS_DIR / DIRS[name] / "model.bin").exists()


def _has_apple() -> bool:
    return NAME == "apple" and os.access(BIN, os.X_OK)


def available() -> bool:
    return _has_apple() or _has_model(FALLBACK if NAME == "apple" else NAME)


def current() -> dict:
    """설정 화면에 보일 것: {"name": 지금 쓰는 초벌 번역(없으면 None), "note": 애플을 못 쓰는 까닭}"""
    if _used["name"]:
        return dict(_used)
    if _has_apple():
        return {"name": "apple", "note": None}
    name = FALLBACK if NAME == "apple" else NAME
    return {"name": name if _has_model(name) else None, "note": "Apple 번역 도우미가 없어요" if NAME == "apple" else None}


def warm(pairs: list[tuple[str, str]]) -> dict[str, float | str]:
    """쓸 언어쌍의 애플 세션을 미리 만든다 (첫 문장이 1초쯤 걸린다). NLLB는 올리지 않는다. {"ja>ko": 걸린 초 | 까닭}"""
    hello, out = {"ko": "안녕하세요.", "en": "Hello.", "ja": "こんにちは。"}, {}
    for src, dst in pairs if _has_apple() else []:
        t0 = time.perf_counter()
        try:
            _apple.translate(hello.get(src, "1"), src, dst)
            out[f"{src}>{dst}"] = round(time.perf_counter() - t0, 3)
        except RuntimeError as e:
            out[f"{src}>{dst}"] = str(e)
    return out


def translate(text: str, src: str, dst: str) -> tuple[str, str]:
    """text를 src → dst로. (번역, 실제로 쓴 것)"""
    name, note = NAME, None
    if NAME == "apple":
        name = FALLBACK
        try:
            if not _has_apple():
                raise RuntimeError("Apple 번역 도우미가 없어요")
            out = _apple.translate(text, src, dst)
            _used.update(name="apple", note=None)
            return out, "apple"
        except Failed:
            raise
        except RuntimeError as e:
            note = str(e)[:200]
            if note != _used["note"]:
                print(f"[worker] Apple 초벌 번역이 안 돼 {name}로 합니다: {note}", flush=True)
            if not _has_model(name):
                raise Failed(note) from e
    out = _cpu_translate(name, text, src, dst)
    _used.update(name=name, note=note)
    return out, name


# ---------- CPU 번역 모델 ----------
def _load(name: str):
    global _model
    with _lock:
        if _model is None:
            import ctranslate2
            path = str(MODELS_DIR / DIRS[name])
            if name.startswith("m2m"):
                from transformers import M2M100Tokenizer as Tok
            else:
                from transformers import AutoTokenizer as Tok
            _model = (ctranslate2.Translator(path, device="cpu", compute_type="int8", intra_threads=THREADS),
                      Tok.from_pretrained(path))
    return _model


def _cpu_translate(name: str, text: str, src: str, dst: str) -> str:
    """작은 모델은 여러 문장을 한 번에 주면 뒤 문장을 빠뜨려서 문장마다 나눠 한 번에(batch) 번역한다"""
    tr, tok = _load(name)
    # 일본어 문장 끝(。？！)은 뒤에 띄어쓰기가 없다
    parts = [p.strip() for p in re.split(r"(?<=[.?!])\s+|(?<=[。？！])", text.strip()) if p.strip()]
    if not parts:
        return ""
    if name.startswith("nllb"):
        tok.src_lang, prefix = NLLB_CODES[src], [NLLB_CODES[dst]]
    else:
        tok.src_lang, prefix = src, [tok.get_lang_token(dst)]
    tokens = [tok.convert_ids_to_tokens(tok.encode(p)) for p in parts]
    res = tr.translate_batch(tokens, target_prefix=[prefix] * len(parts), beam_size=2, max_decoding_length=200)
    return " ".join(tok.decode(tok.convert_tokens_to_ids(r.hypotheses[0][1:]), skip_special_tokens=True).strip()
                    for r in res).strip()
