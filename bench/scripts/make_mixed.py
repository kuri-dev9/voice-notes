"""실시간 번역 시험용: 한국어·영어가 섞인 2인 대화 녹음을 macOS say(TTS)로 만든다.
사용법: python make_mixed.py <출력.wav>   (같은 이름의 .json에 정답 줄 {speaker, start, end, text, lang}을 쓴다)
화자 1(Yuna)은 한국어, 화자 2(Daniel)는 영어로 말하고, 한국어 줄 몇 개에는 영어 용어를 섞었다.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 16000
VOICES = {1: ("Yuna", "ko"), 2: ("Daniel", "en")}
SCRIPT = [
    (1, "안녕하세요, 오늘 회의에 와 주셔서 감사합니다. 먼저 이번 분기 일정부터 이야기해 볼게요."),
    (2, "Thanks for having me. I reviewed the schedule you sent last week."),
    (1, "네, 다음 주 화요일까지 첫 번째 시제품을 마무리하는 게 목표예요."),
    (2, "Tuesday sounds tight. Do we already have the test results from the lab?"),
    (1, "실험실 결과는 어제 받았어요. 배터리 수명이 생각보다 이십 퍼센트 정도 짧게 나왔어요."),
    (2, "Twenty percent is quite a lot. What do you think is causing it?"),
    (1, "아마 대기 전력 문제 같아요. 펌웨어에서 화면이 꺼져도 무선 모듈이 계속 켜져 있어요."),
    (2, "That makes sense. Can your team fix the firmware before Tuesday?"),
    (1, "수정은 이틀이면 될 것 같은데, 다시 시험하려면 하루가 더 필요해요."),
    (2, "Okay, then let's move the deadline to Thursday instead."),
    (1, "목요일이면 충분해요. 그럼 데모는 금요일 오전으로 잡을까요?"),
    (2, "Friday morning works for me. I will invite the sales team as well."),
    (1, "좋아요. 영업팀이 오면 가격 이야기도 나올 텐데, 원가 자료를 미리 준비해 둘게요."),
    (2, "Great. Please also include the shipping cost, because it changed last month."),
    (1, "배송비가 얼마나 올랐는지 알려 주실 수 있어요?"),
    (2, "It went up by about fifteen percent for international orders."),
    (1, "알겠습니다. 그 내용은 API 문서와 같이 공유 드라이브에 올려 둘게요."),
    (2, "Perfect. One more thing, who is responsible for the user manual?"),
    (1, "사용자 설명서는 민지 씨가 맡기로 했어요. 초안은 다음 주 월요일에 나와요."),
    (2, "Good. I would like to review the draft before it goes to the printer."),
    (1, "네, 초안이 나오면 바로 메일로 보내 드릴게요."),
    (2, "Thank you. I think that covers everything for today."),
    (1, "오늘 이야기한 내용은 제가 정리해서 오후에 공유하겠습니다. 수고하셨습니다."),
    (2, "Actually, before we finish, can we talk about the budget for next quarter?"),
    (1, "네, 좋아요. 다음 분기 예산은 지난 분기보다 조금 늘려 달라고 요청할 생각이에요."),
    (2, "How much more do you need, roughly?"),
    (1, "인력 두 명을 더 뽑아야 해서 대략 삼천만 원 정도 더 필요할 것 같아요."),
    (2, "I see. I can support that if you send me a short proposal by the end of the month."),
    (1, "월말까지 제안서를 보내 드릴게요. 채용 계획과 일정도 같이 넣겠습니다."),
    (2, "Sounds good. Let's wrap up here then. Thanks again, and see you on Friday."),
    (1, "네, 금요일에 뵙겠습니다. 감사합니다."),
]
GAPS = [0.7, 1.1, 0.6, 0.9, 1.3, 0.8]  # 차례 사이 쉼(초), 돌아가며 쓴다


def tts(text: str, voice: str, tmp: Path) -> np.ndarray:
    aiff, wav = tmp / "t.aiff", tmp / "t.wav"
    subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff), "-ar", str(SR), "-ac", "1", str(wav)], check=True)
    x, _ = sf.read(str(wav), dtype="float32")
    return x


def main() -> None:
    out = Path(sys.argv[1])
    parts, turns, t = [np.zeros(int(0.8 * SR), dtype=np.float32)], [], 0.8
    rng = np.random.default_rng(0)
    with tempfile.TemporaryDirectory() as d:
        for i, (spk, text) in enumerate(SCRIPT):
            voice, lang = VOICES[spk]
            x = tts(text, voice, Path(d)) * 0.6
            turns.append({"speaker": spk, "start": round(t, 3), "end": round(t + len(x) / SR, 3), "text": text, "lang": lang})
            gap = GAPS[i % len(GAPS)]
            parts += [x, np.zeros(int(gap * SR), dtype=np.float32)]
            t += len(x) / SR + gap
    audio = np.concatenate(parts)
    audio += rng.normal(0, 0.002, len(audio)).astype(np.float32)  # 아주 작은 바닥 잡음 (완전한 무음 방지)
    sf.write(str(out), audio, SR, subtype="PCM_16")
    out.with_suffix(".json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")
    print(out, round(len(audio) / SR, 1), "s", len(turns), "turns")


if __name__ == "__main__":
    main()
