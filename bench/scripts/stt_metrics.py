"""실시간 받아쓰기 맞붙기 공용 지표.

타임라인: [(시각초, 확정 글, 화면 글(확정+임시))...]. 시각은 녹음 시작부터 흐른 시간(오디오 기준).
- 말 시작 → 첫 글자: 정답 차례의 첫 글자에 해당하는 위치까지 화면 글이 처음 늘어난 시각 - 차례 시작
- 말 끝 → 확정: 차례의 마지막 글자에 해당하는 위치까지 확정 글이 처음 늘어난 시각 - 차례 끝
  (최종 확정 글과 정답을 글자 단위로 맞대어 차례 경계가 최종 글의 몇 번째 글자인지 찾는다. 받아쓰기가 틀려도 잴 수 있다)
- 한국어 CER, 영어 WER: 차례마다 최종 글을 잘라 언어별로 모아 잰다. 언어 판별: 잘라 낸 글의 글자(한글/라틴)가 정답 언어와 같은 비율
"""
import difflib
import re

import jiwer
import numpy as np

_KEEP = re.compile(r"[0-9A-Za-z가-힣]")


def norm_map(text: str) -> tuple[str, list[int]]:
    """글자·숫자만 남긴 소문자 글과, 그 글자마다 원래 글의 위치"""
    out, idx = [], []
    for i, ch in enumerate(text):
        if _KEEP.match(ch):
            out.append(ch.lower())
            idx.append(i)
    return "".join(out), idx


def script_lang(text: str) -> str | None:
    h, l = len(re.findall(r"[가-힣]", text)), len(re.findall(r"[A-Za-z]", text))
    if h + l == 0:
        return None
    return "ko" if h and h >= 0.3 * (h + l) else "en"


def evaluate(timeline: list[tuple[float, str, str]], turns: list[dict], final_text: str | None = None) -> dict:
    final = final_text if final_text is not None else (timeline[-1][1] if timeline else "")
    hyp, hyp_idx = norm_map(final)
    ref_parts = [norm_map(t["text"])[0] for t in turns]
    ref = "".join(ref_parts)
    # 정답 글자 위치 → 최종 글 글자 위치 (맞은 구간은 그대로, 사이는 앞쪽 맞은 위치로)
    sm = difflib.SequenceMatcher(None, ref, hyp, autojunk=False)
    r2h = [None] * (len(ref) + 1)
    for a, b, n in sm.get_matching_blocks():
        for k in range(n):
            r2h[a + k] = b + k
    last = 0
    for i in range(len(r2h)):
        if r2h[i] is None:
            r2h[i] = last
        else:
            last = r2h[i]
    bounds, pos = [], 0
    for p in ref_parts:
        bounds.append((pos, pos + len(p)))
        pos += len(p)
    # 타임라인의 확정/화면 글자 수 (정규화 기준)
    tl = [(t, len(norm_map(c)[0]), len(norm_map(v)[0])) for t, c, v in timeline]
    first_lag, final_lag, seg_hyp, per_turn = [], [], [], []
    for (a, b), t in zip(bounds, turns):
        h_start, h_end = r2h[a], r2h[max(a, b - 1)]
        seg_hyp.append(hyp[h_start:r2h[b] if b < len(ref) else len(hyp)])
        fv = next((x[0] for x in tl if x[0] >= t["start"] and x[2] > h_start), None)
        if fv is not None:
            first_lag.append(fv - t["start"])
        fc = next((x[0] for x in tl if x[1] > h_end), None)
        if fc is not None:
            final_lag.append(fc - t["end"])
        per_turn.append({"lang": t.get("lang", "ko"), "첫글자": None if fv is None else round(fv - t["start"], 2),
                         "확정": None if fc is None else round(fc - t["end"], 2)})
    q = lambda xs, p: round(float(np.percentile(xs, p)), 2) if xs else None
    out = {"첫글자_중앙": q(first_lag, 50), "첫글자_p90": q(first_lag, 90),
           "확정_중앙": q(final_lag, 50), "확정_p90": q(final_lag, 90),
           "cer_전체": round(jiwer.cer(ref, hyp or "-"), 4)}
    # 언어별: 최종 원문 글에서 차례 구간을 잘라 언어별로 모은다
    raw_seg = []
    for (a, b) in bounds:
        hs, he = r2h[a], (r2h[b] if b < len(ref) else len(hyp))
        if hs < len(hyp_idx):
            rs = hyp_idx[hs]
            re_ = hyp_idx[he] if he < len(hyp_idx) else len(final)
            raw_seg.append(final[rs:re_])
        else:
            raw_seg.append("")
    words = lambda s: " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())
    for lang in ("ko", "en"):
        idx = [i for i, t in enumerate(turns) if t.get("lang", "ko") == lang]
        if not idx:
            continue
        if lang == "ko":
            out["ko_cer"] = round(jiwer.cer("".join(ref_parts[i] for i in idx), "".join(seg_hyp[i] for i in idx) or "-"), 4)
        else:
            out["en_wer"] = round(jiwer.wer(words(" ".join(turns[i]["text"] for i in idx)),
                                            words(" ".join(raw_seg[i] for i in idx)) or "-"), 4)
    if any("lang" in t for t in turns):
        ok = [script_lang(raw_seg[i]) == t["lang"] for i, t in enumerate(turns) if script_lang(raw_seg[i])]
        out["언어_맞음"] = round(sum(ok) / len(turns), 3)
    for p, seg in zip(per_turn, raw_seg):
        p["글"] = seg
    out["차례별"] = per_turn
    return out
