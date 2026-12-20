"""긴 영상에서 화자가 가장 자주 바뀌는 N분 구간을 고른다 (시험 세트 만들기용).

워커로 전체를 정밀 처리(화자 구분 포함)하고, 30초 간격으로 N분 창을 밀면서
화자가 바뀐 횟수와 화자 수를 센다. 자막(vtt)이 있으면 창마다 자막과 받아쓰기의 CER도 재서
자막이 실제 말소리와 맞는지(번역 자막 등) 확인한다.

사용법: python pick_window.py <오디오> <vtt 또는 -> <정밀 처리 결과 저장 json> [분=5]
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import jiwer
import requests

audio, vtt, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
span = float(sys.argv[4]) * 60 if len(sys.argv) > 4 else 300.0


def ts(s):
    h, m, r = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(r)


if out.exists():
    res = json.loads(out.read_text(encoding="utf-8"))
else:
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", audio, "-ar", "16000", "-ac", "1", str(wav)], check=True)
        with wav.open("rb") as f:
            res = requests.post("http://127.0.0.1:8096/transcribe", files={"audio": ("a.wav", f)},
                                data={"language": "ko", "diarize": "true"}, timeout=3600).json()
    out.write_text(json.dumps({k: res[k] for k in ("text", "lines", "speakers", "duration", "timing")},
                              ensure_ascii=False, indent=1), encoding="utf-8")

cues = []
if vtt != "-":
    for block in Path(vtt).read_text(encoding="utf-8").split("\n\n"):
        m = re.search(r"([\d:.]+) --> ([\d:.]+)[^\n]*\n(.+)", block, re.S)
        if m:
            t = " ".join(re.sub(r"\[[^\]]*\]|@\S+", " ", m.group(3)).split())
            if t:
                cues.append((ts(m.group(1)), ts(m.group(2)), t))
norm = lambda s: re.sub(r"[^\w]|_", "", s.lower())
lines, dur = res["lines"], res["duration"]
print(f"전체 {dur / 60:.1f}분, 화자 {res['speakers']}명, 처리 {res['timing']}")
rows = []
t = 0.0
while t + span <= dur + 1:
    ln = [l for l in lines if t <= (l["start"] + l["end"]) / 2 < t + span]
    changes = sum(a["speaker"] != b["speaker"] for a, b in zip(ln, ln[1:]))
    spk = {l["speaker"]: 0.0 for l in ln}
    for l in ln:
        spk[l["speaker"]] += l["end"] - l["start"]
    major = sum(v >= 10 for v in spk.values())  # 10초 이상 말한 화자
    ref = "".join(norm(c[2]) for c in cues if t <= (c[0] + c[1]) / 2 < t + span)
    cer = jiwer.cer(ref, norm(" ".join(l["text"] for l in ln)) or "-") if ref else None
    rows.append((changes, major, t, cer))
    t += 30
for changes, major, t, cer in sorted(rows, reverse=True)[:5]:
    print(f"  {t / 60:5.1f}분부터: 화자 바뀜 {changes}회, 10초 넘게 말한 화자 {major}명"
          + (f", 자막 대비 CER {cer:.1%}" if cer is not None else ""))
