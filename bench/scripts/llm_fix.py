"""받아쓰기 확정 문장을 로컬 LLM(Ollama gemma4)으로 문맥 보정·번역하는 시험.

입력: apple_eval.py 결과 json (확정 문장 목록), 정답 json
모드:
- fix   : 잘못 들은 단어만 최소한으로 고친다 → 보정 전·후 CER/WER, 차례별로 나빠진/좋아진 수, 문장당 지연
- tr    : 지금 번역 탭과 같은 프롬프트(server/translate.py SYSTEM)로 번역만 → chrF, 지연 (비교 기준)
- fixtr : 보정과 번역을 한 번에(JSON, 고친 글 전체) → 보정 지표 + chrF, 지연
- fixtr2: 서비스와 같은 프롬프트 (고칠 단어 목록 + 번역, server/translate.py FIX_SYSTEM)
번역 chrF는 mixed 녹음(정답 번역 bench/scripts/mt_refs.json)에서만 잰다. 받아쓰기 문장과 정답 차례가 1:1이 아니라서
언어 방향별로 이어 붙인 글끼리 잰다 (같은 방식으로 잰 값끼리만 비교한다).
가드: LLM이 고친 것 중 소리가 비슷한 단어 바꿈만 받아들인 결과도 같이 잰다 (guard 참고)
사용법: worker/.venv/bin/python llm_fix.py <결과.json> <정답.json> <fix|tr|fixtr|fixtr2> [--ctx 4] [--out x.json] [--rescore 앞서 낸 x.json]
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import ast
import json
import os
import sys
import time
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from stt_metrics import evaluate, norm_map, script_lang  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from server import fix_guard  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
NAMES = {"ko": "Korean", "en": "English"}

argv = sys.argv[1:]
opts = {}
for k in ("--ctx", "--out", "--rescore"):
    if k in argv:
        i = argv.index(k); opts[k] = argv[i + 1]; del argv[i:i + 2]
res_path, ref_path, mode = argv[:3]
CTX = int(opts.get("--ctx", 4))
turns = json.load(open(ref_path, encoding="utf-8"))
r = json.load(open(res_path, encoding="utf-8"))["results"][0]

# 확정 문장 목록 (언어 포함)
if r.get("groups"):
    sents = [(g["text"].strip(), g["loc"][:2]) for g in r["groups"] if g["text"].strip()]
else:
    loc = next(iter(r["raw"]))
    sents = [(x["text"].strip(), None) for x in r["raw"][loc] if x.get("final") and x.get("text", "").strip()]
    sents = [(t, script_lang(t) or "ko") for t, _ in sents]

g = json.load(open(os.path.join(ROOT, "data", "glossary.json"), encoding="utf-8"))
terms = [t["term"] for t in sorted(g.get("terms", []), key=lambda t: -t.get("count", 0)) if t.get("term")][:40]

# 번역 탭과 같은 시스템 프롬프트를 server/translate.py에서 그대로 가져온다
src = open(os.path.join(ROOT, "server", "translate.py"), encoding="utf-8").read()
TR_SYSTEM = next(n.value.value for n in ast.parse(src).body
                 if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "SYSTEM")
# fixtr2: 서비스(server/translate.py FIX_SYSTEM)와 같은 프롬프트. 고칠 단어 목록만 받아 fix_guard.apply로 적용한다
FIX2_SYSTEM = next(n.value.value for n in ast.parse(src).body
                   if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "FIX_SYSTEM")

FIX_SYSTEM = """You correct live speech recognition output from a face-to-face meeting in Korean and English.
Each request gives the previous lines for context and one recognized utterance.
- Fix only words that were clearly misheard: sound-alike mistakes, names, technical or product terms, glossary terms, and numbers.
- Keep the speaker's wording, word order, endings and style. Do not paraphrase, summarize, translate or add anything.
- If you are not sure a word is wrong, leave it as it is.
- Output only the corrected utterance, with no quotes or notes.{glossary}"""

FIXTR_SYSTEM = """You are a live interpreter for a face-to-face meeting between English and Korean speakers.
Each request gives the previous lines for context and one utterance from speech recognition, with the target language.
1. First correct the utterance: fix only words that were clearly misheard (sound-alike mistakes, names, technical terms, glossary terms, numbers). Keep the wording, word order and style. If unsure, leave it.
2. Then translate the corrected utterance naturally and briefly into the target language, without adding anything that was not said. Keep names, numbers and product terms.
Answer as JSON: {{"fixed": "<corrected utterance>", "translation": "<translation>"}}{glossary}"""


def chat(system, user, fmt=None):
    payload = {"model": MODEL, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
               "think": False, "stream": False, "keep_alive": "5m", "options": {"temperature": 0.0, "num_predict": 256}}
    if fmt:
        payload["format"] = fmt
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    d = json.load(urllib.request.urlopen(req, timeout=120))
    return d["message"]["content"].strip(), time.perf_counter() - t0


gl = ("\nGlossary: " + ", ".join(terms)) if terms else ""
outs, lat = [], []
if "--rescore" in opts:  # 저장된 출력으로 다시 채점 (LLM을 다시 부르지 않는다)
    outs = json.load(open(opts["--rescore"], encoding="utf-8"))["outputs"]
    lat = [o["sec"] for o in outs]
    sents = []
else:
    chat("You are helpful.", "hi")  # 모델 올리기 (재지 않는다)
for i, (text, lang) in enumerate(sents):
    prev = [o["fixed"] for o in outs[-CTX:]]
    ctx = ("Previous lines:\n" + "\n".join(prev) + "\n\n") if prev else ""
    dst = "en" if lang == "ko" else "ko"
    if mode == "fix":
        out, sec = chat(FIX_SYSTEM.format(glossary=gl), f"{ctx}Utterance:\n{text}")
        o = {"orig": text, "lang": lang, "fixed": out.strip('"').strip() or text}
    elif mode == "tr":
        a, b = sorted([NAMES["ko"], NAMES["en"]])
        out, sec = chat(TR_SYSTEM.format(a=a, b=b, glossary=gl), f"{ctx}Translate into {NAMES[dst]}:\n{text}")
        o = {"orig": text, "lang": lang, "fixed": text, "translation": out.strip('"').strip()}
    elif mode == "fixtr2":
        a, b = sorted([NAMES["ko"], NAMES["en"]])
        out, sec = chat(FIX2_SYSTEM.format(a=a, b=b, glossary=gl), f"{ctx}Target language: {NAMES[dst]}\nUtterance:\n{text}",
                        fmt="json")
        try:
            j = json.loads(out)
            fixed = fix_guard.apply(text, j.get("fixes"))[0]
            o = {"orig": text, "lang": lang, "fixed": fixed, "translation": str(j.get("translation") or "").strip()}
        except json.JSONDecodeError:
            o = {"orig": text, "lang": lang, "fixed": text, "translation": out, "json_error": True}
    else:
        out, sec = chat(FIXTR_SYSTEM.format(glossary=gl), f"{ctx}Target language: {NAMES[dst]}\nUtterance:\n{text}", fmt="json")
        try:
            j = json.loads(out)
            o = {"orig": text, "lang": lang, "fixed": (j.get("fixed") or text).strip(), "translation": (j.get("translation") or "").strip()}
        except json.JSONDecodeError:
            o = {"orig": text, "lang": lang, "fixed": text, "translation": out, "json_error": True}
    o["sec"] = round(sec, 3)
    outs.append(o); lat.append(sec)
    print(f"[{i + 1}/{len(sents)}] {sec:.2f}s {text[:40]} → {o['fixed'][:40]}", file=sys.stderr)


def guard(orig, fixed):
    """서비스와 같은 안전장치 (server/fix_guard.py): 소리가 비슷한 단어 바꿈만 받아들인다"""
    return fix_guard.guard(orig, fixed)[0]


def turn_errors(final):
    """차례별 오류: 한국어는 CER, 영어는 WER"""
    import jiwer
    m = evaluate([(0, final, final)], turns, final_text=final)
    errs = []
    for t, p in zip(turns, m["차례별"]):
        ref, hyp = norm_map(t["text"])[0], norm_map(p["글"])[0]
        if t.get("lang", "ko") == "en":
            w = lambda s: " ".join("".join(c if c.isalnum() else " " for c in s.lower()).split())
            errs.append(jiwer.wer(w(t["text"]), w(p["글"]) or "-"))
        else:
            errs.append(jiwer.cer(ref, hyp or "-"))
    return m, errs


for o in outs:
    o["guarded"] = guard(o["orig"], o["fixed"])
before_text = " ".join(o["orig"] for o in outs)
after_text = " ".join(o["fixed"] for o in outs)
mb, eb = turn_errors(before_text)
ma, ea = turn_errors(after_text)
mg, eg = turn_errors(" ".join(o["guarded"] for o in outs))
q = lambda xs, p: round(float(np.percentile(xs, p)), 2)
res = {"모드": mode, "문장수": len(outs), "지연_중앙": q(lat, 50), "지연_p90": q(lat, 90),
       "고친_문장": sum(o["orig"] != o["fixed"] for o in outs),
       "전_cer": mb["cer_전체"], "후_cer": ma["cer_전체"],
       "전_ko_cer": mb.get("ko_cer"), "후_ko_cer": ma.get("ko_cer"), "전_en_wer": mb.get("en_wer"), "후_en_wer": ma.get("en_wer"),
       "나빠진_차례": sum(a > b + 1e-9 for a, b in zip(ea, eb)), "좋아진_차례": sum(a < b - 1e-9 for a, b in zip(ea, eb)),
       "차례수": len(turns),
       "가드_ko_cer": mg.get("ko_cer"), "가드_en_wer": mg.get("en_wer"), "가드_고친_문장": sum(o["orig"] != o["guarded"] for o in outs),
       "가드_나빠진_차례": sum(a > b + 1e-9 for a, b in zip(eg, eb)), "가드_좋아진_차례": sum(a < b - 1e-9 for a, b in zip(eg, eb))}
if mode in ("tr", "fixtr", "fixtr2") and "mixed" in ref_path:
    import sacrebleu
    refs = json.load(open(os.path.join(os.path.dirname(__file__), "mt_refs.json"), encoding="utf-8"))
    for lang in ("ko", "en"):
        hyp = " ".join(o["translation"] for o in outs if o["lang"] == lang)
        ref = " ".join(refs[i] for i, t in enumerate(turns) if t["lang"] == lang)
        res[f"chrf_{lang}2{'en' if lang == 'ko' else 'ko'}"] = round(sacrebleu.corpus_chrf([hyp], [[ref]]).score, 1)
print(json.dumps(res, ensure_ascii=False))
if "--out" in opts:
    json.dump({**res, "outputs": outs}, open(opts["--out"], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
