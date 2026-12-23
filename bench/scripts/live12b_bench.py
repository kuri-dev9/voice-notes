"""실시간 번역 측정 (한 번만): TongHae 시험 문장을 우리 실시간 번역 코드 그대로(server/live_tr.py + term_match.py + amounts.py)
이 맥 Ollama의 번역 모델(gemma4:12b)에 차례로 넣어 시간과 번역을 기록한다.

사용: BENCH_ALLOW_MODELS=1 python3 live12b_bench.py <TongHae 폴더> <결과 jsonl> <결과 md>
  인자를 빼면 bench/data/tonghae/(이 맥에만 둔 시험 재료, git에 없음)를 읽고 bench/results/live12b.jsonl·.md에 쓴다
- 입력: sentences.jsonl·sentences_biz.jsonl의 ko가 아닌 문장(문장마다 문맥 없이), dialogue.jsonl 전체(순서대로, 직전 2턴 문맥이 쌓인다.
  한국어 턴은 번역하지 않고 문맥으로만 쓴다 — 실시간 세션과 같다)
- 용어집: TongHae glossary_lte.csv·glossary_biz.csv를 우리 용어집 형식으로 바꿔 Matcher에 넣는다 (term = 지정 번역, misheard_as = 표기·읽기들)
- 예열 1회는 집계에서 뺀다. 병렬 없음, 반복 없음. 끝나면 keep_alive 0으로 모델을 내린다
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import asyncio
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("OLLAMA_URL", "http://127.0.0.1:11434")

import httpx  # noqa: E402

from server import live_tr, term_match  # noqa: E402

PAREN = re.compile(r"\s*[(（][^()（）]*[)）]")
SPOKEN = ("canonical", "ko", "ja", "en_spoken", "ko_spoken", "ja_spoken", "asr_confusions")


def target(row: dict) -> str:
    """TongHae prompt_ko와 같다: keep_as_is면 표준 표기, 아니면 ko에서 괄호 풀이를 뺀 것"""
    if (row.get("keep_as_is") or "").strip() == "1":
        return PAREN.sub("", row["canonical"]).strip() or row["canonical"]
    ko = row.get("ko") or row["canonical"]
    return PAREN.sub("", ko).strip() or ko


def glossary_terms(folder: Path) -> list[dict]:
    out = []
    for name in ("glossary_lte.csv", "glossary_biz.csv"):
        with open(folder / name, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if not any((row.get(c) or "").strip() for c in SPOKEN):
                    continue
                forms = []
                for c in SPOKEN:
                    for v in (row.get(c) or "").split("|"):
                        v = v.strip()
                        if v:
                            forms += [v, PAREN.sub("", v).strip()]
                out.append({"term": target(row), "misheard_as": [v for v in dict.fromkeys(forms) if v]})
    return out


def judge(out: str, ref: str, terms: list[dict]) -> list[str]:
    flags = []
    squash = lambda s: re.sub(r"\s+", "", s).casefold()
    for t in terms:
        if t["kind"] != "sound" and squash(t["term"]) not in squash(out):
            flags.append(f"용어 '{t['term']}' 안 나옴")
    if re.search(r"[\u3040-\u30ff]", out):
        flags.append("가나 남음")
    if re.search(r"[A-Za-z]+(?:[\s,'-]+[A-Za-z]+){3,}", out):
        flags.append("영어 문장 남음")
    if re.search(r"[(（]", out) and not re.search(r"[(（]", ref):
        flags.append("괄호 붙음")
    if "\n" in out.strip() or re.search(r"번역|설명|원문|^\"|\"$", out):
        flags.append("설명·따옴표 붙음")
    return flags


class Sampler(threading.Thread):
    """1초마다 GPU 사용률과 남은 메모리를 읽기만 한다"""
    def __init__(self):
        super().__init__(daemon=True)
        self.gpu, self.free, self.stop = [], [], threading.Event()

    def run(self):
        while not self.stop.wait(1.0):
            try:
                g = re.findall(r'"Device Utilization %"=(\d+)', subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True, timeout=3).stdout)
                if g:
                    self.gpu.append(int(g[0]))
                vm = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=3).stdout
                page = int(re.search(r"page size of (\d+)", vm).group(1))
                pages = sum(int(re.search(rf"{k}:\s+(\d+)", vm).group(1)) for k in ("Pages free", "Pages inactive", "Pages speculative"))
                self.free.append(round(pages * page / 2**30, 1))
            except Exception:
                pass


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q / 100 * (len(xs) - 1))))] if xs else None


async def main(folder: Path, out_jsonl: Path, out_md: Path):
    load = lambda n: [json.loads(x) for x in open(folder / n, encoding="utf-8") if x.strip()]
    singles = [s for n in ("sentences.jsonl", "sentences_biz.jsonl") for s in load(n) if s["lang"] != "ko"]
    dialogue = load("dialogue.jsonl")
    matcher = term_match.Matcher(glossary_terms(folder))
    tr = live_tr.LiveTranslator(client=httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5)))
    print(f"모델 {tr.model} @ {tr.url}, 용어 패턴 {matcher.n_patterns}개, 문장 {len(singles)} + 대화 {len(dialogue)}", flush=True)
    sampler = Sampler()
    sampler.start()
    t_all = time.perf_counter()
    t0 = time.perf_counter()
    await tr.translate("Good morning.", "en", {})  # 예열 (집계 안 함)
    warm = round((time.perf_counter() - t0) * 1000)
    recs = []
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    log = open(out_jsonl, "w", encoding="utf-8")  # 문장마다 바로 적는다 (도중에 멈춰도 남게)

    async def one(s, set_name):
        found = matcher.correct(s["text"])
        out, info = await tr.translate(s["text"], s["lang"], found)
        d = tr.last_done
        toks = d.get("eval_count") or 0
        rec = {"id": s["id"], "set": set_name, "lang": s["lang"], "text": s["text"], "translation": out, "ref_ko": s["ref_ko"],
               "ttft_ms": round((info["first"] or 0) * 1000), "total_ms": round(info["sec"] * 1000), "out_tokens": toks,
               "tok_s": round(toks / (d["eval_duration"] / 1e9), 1) if d.get("eval_duration") else None,
               "prompt_tokens": d.get("prompt_eval_count"), "terms": [f"{t['surface']} = {t['term']}" + (" (발음)" if t["kind"] == "sound" else "") for t in found["terms"]],
               "amounts": [a["text"] for a in found["amounts"]], "nuance": [n["term"] for n in found["nuance"]],
               "truncated": info["truncated"], "flags": judge(out, s["ref_ko"], found["terms"])}
        recs.append(rec)
        log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log.flush()
        print(f"{rec['id']:5} {rec['ttft_ms']:5}ms {rec['total_ms']:5}ms {toks:3}tok {rec['flags'] or ''}", flush=True)

    for s in singles:
        tr.history = []  # 낱문장은 서로 이어지지 않는다
        await one(s, "sentence")
    tr.history = []
    for s in dialogue:
        if s["lang"] == "ko":
            tr.remember(s["text"], s["text"])  # 실시간 세션처럼 한국어 턴은 문맥으로만
            continue
        await one(s, "dialogue")
    took = round(time.perf_counter() - t_all, 1)
    sampler.stop.set()
    out_md.parent.mkdir(parents=True, exist_ok=True)
    # 모델 내리기
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{tr.url}/api/generate", json={"model": tr.model, "keep_alive": 0})
        unloaded = r.status_code == 200
    await tr.aclose()

    log.close()
    tt, tot = [r["ttft_ms"] for r in recs], [r["total_ms"] for r in recs]
    e2e = [450 + x for x in tot]
    tps = [r["tok_s"] for r in recs if r["tok_s"]]
    summ = {"n": len(recs), "warmup_ms": warm, "ttft_p50": pct(tt, 50), "ttft_p90": pct(tt, 90), "total_p50": pct(tot, 50), "total_p90": pct(tot, 90),
            "e2e_1s": round(sum(x <= 1000 for x in e2e) / len(e2e) * 100), "e2e_2s": round(sum(x <= 2000 for x in e2e) / len(e2e) * 100),
            "tok_s_p50": pct(tps, 50), "tok_s_min": min(tps) if tps else None, "flagged": sum(bool(r["flags"]) for r in recs),
            "took_sec": took, "gpu_util_max": max(sampler.gpu) if sampler.gpu else None, "gpu_util_p50": pct(sampler.gpu, 50),
            "free_gb_min": min(sampler.free) if sampler.free else None, "unloaded": unloaded}
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    md = [f"# 실시간 번역 측정 ({tr.model}, {len(recs)}문장)", "", "```", json.dumps(summ, ensure_ascii=False, indent=1), "```", "",
          "| id | 원문 | 번역 | 정답 | 걸린 용어 | 전체 ms | 자동 판정 |", "|---|---|---|---|---|---|---|"]
    md += [f"| {r['id']} | {esc(r['text'])} | {esc(r['translation'])} | {esc(r['ref_ko'])} | {esc(', '.join(r['terms']))} | {r['total_ms']} | {esc(', '.join(r['flags']))} |" for r in recs]
    out_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(summ, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    args = sys.argv[1:]
    folder = Path(args[0]) if args else ROOT / "bench" / "data" / "tonghae"
    if not (folder / "sentences.jsonl").exists():
        sys.exit(f"시험 재료가 없어요: {folder} (bench/data/tonghae/README.md를 보고 받아 두세요)")
    asyncio.run(main(folder, Path(args[1]) if len(args) > 1 else ROOT / "bench" / "results" / "live12b.jsonl",
                     Path(args[2]) if len(args) > 2 else ROOT / "bench" / "results" / "live12b.md"))
