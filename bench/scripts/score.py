"""전사 결과들의 CER(글자 오류율)과 속도를 비교한다.

정규화: 공백·문장부호를 지우고 글자만 비교. 정답은 숫자를 한글로 적어서("스물"),
아라비아 숫자를 쓴 결과는 불리하므로 숫자가 나온 문장은 따로 집계한다.
사용법: python score.py <testset 디렉터리> <결과 json>...
"""
import json
import re
import sys
from pathlib import Path

import jiwer
import soundfile as sf

testset = Path(sys.argv[1])
refs = json.loads((testset / "utt" / "refs.json").read_text(encoding="utf-8"))
conv_ref = " ".join(t["text"] for t in json.loads((testset / "conv.json").read_text(encoding="utf-8")))
utt_audio = sum(sf.info(str(testset / "utt" / f"{k}.wav")).duration for k in refs)
conv_audio = sf.info(str(testset / "conv.wav")).duration


def norm(s: str) -> str:
    return re.sub(r"[^\w]|_", "", s)


def cer(pairs) -> float:
    r, h = zip(*pairs)
    return jiwer.cer([norm(x) for x in r], [norm(x) or "-" for x in h])


print(f"{'구성':<28}{'CER 전체':>9}{'숫자 제외':>9}{'문장 RTF':>9}{'대화 CER':>9}{'대화 RTF':>9}")
for path in sys.argv[2:]:
    res = json.loads(Path(path).read_text(encoding="utf-8"))
    pairs = [(refs[k], v["text"]) for k, v in res["utt"].items()]
    no_digit = [(r, h) for r, h in pairs if not re.search(r"\d", h)]
    utt_sec = sum(v["elapsed"] for v in res["utt"].values())
    print(f"{Path(path).stem:<28}{cer(pairs):>9.1%}{cer(no_digit):>9.1%}{utt_sec / utt_audio:>9.3f}"
          f"{cer([(conv_ref, res['conv']['text'])]):>9.1%}{res['conv']['elapsed'] / conv_audio:>9.3f}")
print(f"\n오디오 길이: 문장 {len(refs)}개 합계 {utt_audio:.0f}초, 대화 {conv_audio:.0f}초. "
      f"RTF = 처리 시간 / 오디오 길이 (낮을수록 빠름, 1.0 = 실시간과 같은 속도)")
