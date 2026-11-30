"""긴 유튜브 음성을 N분 조각으로 잘라 시험용 wav와 정답 json을 만든다.

자막(vtt)이 있으면 조각 구간에 걸친 자막 문장을 정답으로 쓴다 (화면 설명용 [대괄호] 자막은 뺀다).
자막이 없으면 정답 json 대신 빈 목록을 쓴다 (stream_sim은 정밀 처리 결과를 기준으로 비교하게 된다).
결과: <출력>/<이름>_<i>.wav, <이름>_<i>.ref.json ([{speaker:"?", start, end, text}])

사용법: python yt_chunks.py <오디오> <vtt 또는 -> <출력 디렉터리> <이름> <분> <조각 번호,...>
조각 번호 대신 "@초"를 주면 그 시각부터 자르고 파일 이름에 번호를 붙이지 않는다 (예: @1020 → <이름>.wav)
"""
import json
import re
import subprocess
import sys
from pathlib import Path

audio, vtt, out, name, minutes, idxs = sys.argv[1:7]
out = Path(out)
out.mkdir(parents=True, exist_ok=True)
span = float(minutes) * 60


def ts(s: str) -> float:
    h, m, rest = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


cues = []
if vtt != "-":
    for block in Path(vtt).read_text(encoding="utf-8").split("\n\n"):
        m = re.search(r"([\d:.]+) --> ([\d:.]+)[^\n]*\n(.+)", block, re.S)
        if not m:
            continue
        text = re.sub(r"\[[^\]]*\]", " ", m.group(3).replace("\n", " "))
        text = re.sub(r"&amp;", "&", text)
        text = re.sub(r"(^|\s)-\s", " ", text)
        text = " ".join(text.split())
        if text:
            cues.append({"start": ts(m.group(1)), "end": ts(m.group(2)), "text": text})

for x in idxs.split(","):
    s0 = float(x[1:]) if x.startswith("@") else int(x) * span
    stem = name if x.startswith("@") else f"{name}_{x}"
    wav = out / f"{stem}.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(s0), "-t", str(span), "-i", audio,
                    "-ar", "16000", "-ac", "1", str(wav)], check=True)
    # 조각 경계에 걸친 자막은 가운데 시각이 조각 안에 있으면 넣는다
    ref = [{"speaker": "?", "start": round(c["start"] - s0, 3), "end": round(c["end"] - s0, 3), "text": c["text"]}
           for c in cues if s0 <= (c["start"] + c["end"]) / 2 < s0 + span]
    (out / f"{stem}.ref.json").write_text(json.dumps(ref, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{wav.name}: {s0 / 60:.0f}~{(s0 + span) / 60:.0f}분, 자막 {len(ref)}줄")
