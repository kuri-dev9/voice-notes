"""한·일 회의 번역 시험용: 한국어(Yuna)·일본어(Kyoko) 2인 대화 녹음을 macOS say(TTS)로 만든다.
사용법: python make_kojp.py <출력.wav> [--en]   (같은 이름의 .json에 정답 줄 {speaker, start, end, text, lang}을 쓴다)
--en: 영어 말(Samantha, 화자 3) 4차례를 사이사이에 섞는다 (한·일 회의에 영어가 섞일 때 시험)
만드는 방식은 make_mixed.py(한·영)와 같다.
"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_mixed import GAPS, SR, tts  # noqa: E402

VOICES = {1: ("Yuna", "ko"), 2: ("Kyoko", "ja"), 3: ("Samantha", "en")}
SCRIPT = [
    (1, "안녕하세요, 오늘 회의에 와 주셔서 감사합니다. 먼저 이번 분기 일정부터 이야기해 볼게요."),
    (2, "よろしくお願いします。先週いただいたスケジュールを拝見しました。"),
    (1, "네, 다음 주 화요일까지 첫 번째 시제품을 마무리하는 게 목표예요."),
    (2, "火曜日は少し厳しいですね。試験の結果はもう出ていますか。"),
    (1, "실험실 결과는 어제 받았어요. 배터리 수명이 생각보다 이십 퍼센트 정도 짧게 나왔어요."),
    (2, "二十パーセントはかなり大きいですね。原因は何だと思いますか。"),
    (1, "아마 대기 전력 문제 같아요. 화면이 꺼져도 무선 모듈이 계속 켜져 있어요."),
    (2, "なるほど。火曜日までにファームウェアを修正できますか。"),
    (1, "수정은 이틀이면 될 것 같은데, 다시 시험하려면 하루가 더 필요해요."),
    (2, "分かりました。では締め切りを木曜日に変更しましょう。"),
    (1, "목요일이면 충분해요. 그럼 데모는 금요일 오전으로 잡을까요?"),
    (2, "金曜日の午前で大丈夫です。営業チームも招待します。"),
    (1, "좋아요. 원가 자료는 제가 미리 준비해 둘게요."),
    (2, "ありがとうございます。送料も先月変わったので、一緒に入れてください。"),
    (1, "배송비가 얼마나 올랐는지 알려 주실 수 있어요?"),
    (2, "海外の注文は約十五パーセント上がりました。"),
    (1, "알겠습니다. 오늘 이야기한 내용은 제가 정리해서 오후에 공유하겠습니다."),
    (2, "よろしくお願いします。では金曜日にお会いしましょう。"),
]
# --en: 이 차례 번호 뒤에 영어 말을 끼운다
EN_AFTER = {
    3: "Sorry to jump in. The lab report says the battery drains mostly in standby mode.",
    9: "I can share the updated firmware schedule with both teams by tomorrow.",
    13: "Please send me the cost sheet too, I need it for the budget review.",
    16: "Thanks everyone. I will join the demo on Friday as well.",
}


def main() -> None:
    out = Path(sys.argv[1])
    script = []
    for i, turn in enumerate(SCRIPT):
        script.append(turn)
        if "--en" in sys.argv and i in EN_AFTER:
            script.append((3, EN_AFTER[i]))
    parts, turns, t = [np.zeros(int(0.8 * SR), dtype=np.float32)], [], 0.8
    rng = np.random.default_rng(0)
    with tempfile.TemporaryDirectory() as d:
        for i, (spk, text) in enumerate(script):
            voice, lang = VOICES[spk]
            x = tts(text, voice, Path(d)) * 0.6
            turns.append({"speaker": spk, "start": round(t, 3), "end": round(t + len(x) / SR, 3), "text": text, "lang": lang})
            gap = GAPS[i % len(GAPS)]
            parts += [x, np.zeros(int(gap * SR), dtype=np.float32)]
            t += len(x) / SR + gap
    audio = np.concatenate(parts)
    audio += rng.normal(0, 0.002, len(audio)).astype(np.float32)
    sf.write(str(out), audio, SR, subtype="PCM_16")
    out.with_suffix(".json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")
    print(out, round(len(audio) / SR, 1), "s", len(turns), "turns")


if __name__ == "__main__":
    main()
