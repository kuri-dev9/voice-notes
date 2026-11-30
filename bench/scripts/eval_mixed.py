"""한국어+영어 혼합 대화 평가: 영어 용어 적중률, CER, 화자 정확도.

결과 json들은 {"text": ..., "lines": [{speaker,start,end,text}]?} 형식.
- 영어 용어 적중률: 정답의 영어 토큰(대소문자 무시)이 결과에도 영어로 나온 비율 (등장 횟수 기준)
- CER: 소문자화, 공백·문장부호 제거 후 글자 오류율
사용법: python eval_mixed.py <정답 json> <이름=결과 json>...
"""
import collections
import json
import re
import sys
from pathlib import Path

import jiwer
import numpy as np
from scipy.optimize import linear_sum_assignment

turns = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
ref_text = " ".join(t["text"] for t in turns)
EN = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def norm(s):
    return re.sub(r"[^\w]|_", "", s.lower())


def terms(s):
    return collections.Counter(m.lower() for m in EN.findall(s))


def speaker_acc(lines):
    hyp = sorted({l["speaker"] for l in lines}); ref = sorted({t["speaker"] for t in turns})
    m = np.zeros((len(hyp), len(ref)))
    for l in lines:
        for t in turns:
            ov = min(l["end"], t["end"]) - max(l["start"], t["start"])
            if ov > 0:
                m[hyp.index(l["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return m[r, c].sum() / m.sum()


ref_terms = terms(ref_text)
total = sum(ref_terms.values())
print(f"정답: 영어 토큰 {total}개 (종류 {len(ref_terms)}개), 화자 {len({t['speaker'] for t in turns})}명\n")
print(f"{'구성':<26}{'영어용어 적중':>12}{'CER':>8}{'화자':>12}   놓친 용어 (많은 순)")
for spec in sys.argv[2:]:
    name, path = spec.split("=", 1)
    res = json.loads(Path(path).read_text(encoding="utf-8"))
    hyp_terms = terms(res["text"])
    hit = sum(min(n, hyp_terms[t]) for t, n in ref_terms.items())
    missed = collections.Counter({t: n - min(n, hyp_terms[t]) for t, n in ref_terms.items() if n > hyp_terms[t]})
    cer = jiwer.cer(norm(ref_text), norm(res["text"]) or "-")
    spk = (f"{len({l['speaker'] for l in res['lines']})}명 {speaker_acc(res['lines']):.0%}"
           if res.get("lines") else "-")
    miss = ", ".join(f"{t}" + (f"×{n}" if n > 1 else "") for t, n in missed.most_common(12))
    print(f"{name:<26}{hit / total:>11.0%}{cer:>9.1%}{spk:>12}   {miss}")
