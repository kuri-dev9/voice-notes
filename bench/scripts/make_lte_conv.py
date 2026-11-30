"""LTE 망 운영 회의를 가정한 한국어+영어 혼합 대화를 macOS TTS(say)로 만든다.

정답 문장을 정확히 알 수 있어서 영어 용어가 제대로 받아써지는지(용어 적중률) 잴 수 있다.
화자별로 다른 목소리를 쓰고 음량을 다르게 하며, 배경 소음 버전도 만든다.
결과: lte6.wav, lte6_noisy.wav, lte6.json (차례별 화자/시작/끝/정답)

사용법: python make_lte_conv.py <출력 디렉터리> [--voice 목소리]
--voice를 주면 모든 화자를 그 목소리 하나로 만든다 (음량은 화자마다 다름). 파일 이름 끝에 _목소리(소문자)가 붙는다.
기계음이 강한 목소리 때문에 받아쓰기 모델 비교가 흔들릴 때 쓴다 (예: --voice Yuna → lte6_yuna.wav).
"""
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 16000
args = sys.argv[1:]
one_voice = args[args.index("--voice") + 1] if "--voice" in args else None
out = Path(args[0])
NAME = f"lte6_{one_voice.lower()}" if one_voice else "lte6"
out.mkdir(parents=True, exist_ok=True)
rng = random.Random(5)

VOICES = {  # 화자 → macOS 목소리
    "A": "Yuna", "B": "Reed (한국어(한국))", "C": "Flo (한국어(한국))",
    "D": "Rocko (한국어(한국))", "E": "Shelley (한국어(한국))", "F": "Grandpa (한국어(한국))",
}
if one_voice:
    VOICES = {s: one_voice for s in VOICES}

SCRIPT = [
    ("A", "자 그럼 오늘 주간 LTE 품질 회의 시작하겠습니다. 먼저 지난주 KPI부터 볼까요?"),
    ("B", "네, 전체적으로 call drop rate는 0.4%로 안정적인데, 강남 클러스터만 1.2%까지 올라갔어요."),
    ("A", "강남이면 지난주에 eNB 교체한 사이트 쪽인가요?"),
    ("B", "맞아요. 교체한 세 개 사이트 주변에서 handover failure가 많이 늘었습니다."),
    ("C", "그거 neighbor list가 제대로 안 넘어간 거 아니에요? 교체할 때 X2 설정도 다시 해야 하잖아요."),
    ("B", "X2는 정상이고요, PCI 충돌이 두 군데서 확인됐어요."),
    ("D", "PCI collision이면 바로 바꿔야죠. 어느 셀이에요?"),
    ("B", "PCI 211번이랑 인접 셀이 같은 값을 쓰고 있었어요. 오늘 오후에 변경 작업 잡아 두겠습니다."),
    ("A", "좋아요. 그리고 RSRP 분포는 어때요?"),
    ("E", "drive test 결과로 보면 RSRP가 마이너스 110 dBm 이하인 구간이 역삼역 주변에 좀 있어요."),
    ("E", "SINR도 3 dB 아래로 떨어지는 지점이 많아서, interference 영향이 있는 것 같습니다."),
    ("C", "그 지역은 건물이 높아서 tilt를 조정해 봐야 할 것 같아요. electrical tilt 2도 정도 내려 보면 어때요?"),
    ("D", "tilt 내리면 coverage가 줄어드니까, 옆 셀 overshooting부터 먼저 확인하는 게 좋겠어요."),
    ("A", "둘 다 확인해 보죠. 다음은 VoLTE 품질 얘기해 볼까요?"),
    ("F", "VoLTE call setup success rate는 99.2%인데, 통화 중 끊김이 출퇴근 시간에 몰려 있어요."),
    ("F", "그 시간대에 PRB utilization이 85%를 넘어가요."),
    ("B", "PRB가 그 정도면 용량 문제네요. carrier aggregation 적용된 셀인가요?"),
    ("F", "일부만 적용돼 있어요. 1.8 GHz랑 2.6 GHz 조합으로 CA 확대하는 걸 검토하고 있습니다."),
    ("E", "CA 늘리면 downlink throughput은 좋아지는데, uplink는 그대로라 VoLTE에는 큰 차이 없을 수도 있어요."),
    ("C", "그러면 QCI 1 bearer 우선순위 파라미터도 같이 봐야겠네요."),
    ("A", "맞아요. scheduler 설정이랑 같이 묶어서 보죠. 혹시 CQI 통계도 뽑아 봤어요?"),
    ("D", "네, 평균 CQI가 9 정도인데, 문제 셀들은 6 이하로 나와요."),
    ("D", "MIMO rank도 대부분 rank 1이라서 throughput이 잘 안 나옵니다."),
    ("B", "안테나 쪽 문제일 수도 있으니까 VSWR 알람도 확인해 봐야겠어요."),
    ("F", "VSWR 알람은 지난달에 한 번 떴다가 사라졌어요. 현장 점검을 한 번 요청해 두겠습니다."),
    ("A", "좋습니다. 그 다음에 5G NR 쪽 얘기도 잠깐 할게요. NSA 앵커 셀 영향은 없었어요?"),
    ("E", "NR 붙는 단말이 늘면서 LTE 앵커 셀 RRC connected user 수가 20% 정도 늘었어요."),
    ("C", "그러면 SgNB addition 실패율도 같이 봐야겠네요. B1 threshold가 너무 낮게 잡혀 있을 수도 있어요."),
    ("D", "B1 threshold는 마이너스 105 dBm으로 되어 있는데, 마이너스 100 정도로 올려 보면 어떨까요?"),
    ("A", "그건 시험 클러스터 하나에만 먼저 적용해 보고 결과 보고 확대하죠."),
    ("B", "그리고 core 쪽에서 MME 로그를 보니까 TAU 요청이 갑자기 많아진 시간이 있었어요."),
    ("F", "그때 paging 실패도 같이 올라갔나요?"),
    ("B", "네, paging success rate가 98%에서 95%로 떨어졌습니다."),
    ("E", "TAC 경계가 바뀌면서 생긴 걸 수도 있어요. tracking area 설계를 다시 봐야 할 것 같아요."),
    ("C", "S1 인터페이스 쪽 에러는 없었고요?"),
    ("B", "S1 setup failure는 없었고, 일시적인 SCTP 재연결만 몇 번 있었어요."),
    ("A", "알겠습니다. 정리하면 PCI 변경, tilt 검토, CA 확대, B1 threshold 시험, 이렇게 네 가지네요."),
    ("D", "변경 작업 전에 parameter 백업은 꼭 해 두고, 문제 생기면 바로 rollback 할 수 있게 하죠."),
    ("F", "KPI 대시보드에 변경 전후 비교 화면도 추가해 두겠습니다."),
    ("A", "좋아요. 다음 회의는 다음 주 화요일 오후 두 시에 하겠습니다. 수고하셨습니다."),
]


def tts(voice: str, text: str, path: Path) -> np.ndarray:
    subprocess.run(["say", "-v", voice, "-o", str(path), "--data-format=LEI16@16000", text], check=True)
    audio, sr = sf.read(str(path), dtype="float32")
    assert sr == SR, sr
    nz = np.where(np.abs(audio) > 0.003)[0]  # 앞뒤 무음 정리
    return audio[max(0, nz[0] - 800):nz[-1] + 800] if len(nz) else audio


gain = {s: 10 ** (rng.uniform(-6, 6) / 20) for s in VOICES}
audio, turns, t, prev = [], [], 0.0, None
with tempfile.TemporaryDirectory() as tmp:
    for i, (spk, text) in enumerate(SCRIPT):
        if prev is not None:
            gap = rng.uniform(0.15, 0.3) if spk == prev else rng.uniform(0.3, 0.8)
            audio.append(np.zeros(int(gap * SR), dtype="float32"))
            t += gap
        clip = tts(VOICES[spk], text, Path(tmp) / f"{i}.wav") * gain[spk] * 0.6
        turns.append({"speaker": spk, "start": round(t, 3), "end": round(t + len(clip) / SR, 3), "text": text})
        audio.append(clip)
        t += len(clip) / SR
        prev = spk

clean = np.concatenate(audio)
clean = clean / max(1.0, np.abs(clean).max() / 0.95)
sf.write(out / f"{NAME}.wav", clean, SR, subtype="PCM_16")
noise = np.cumsum(np.random.default_rng(5).standard_normal(len(clean))).astype("float32")
noise -= np.convolve(noise, np.ones(400) / 400, mode="same")
speech_rms = np.sqrt(np.mean(clean[np.abs(clean) > 0.01] ** 2))
noise *= speech_rms / np.sqrt(np.mean(noise ** 2)) / 10 ** (15 / 20)
noisy = clean + noise
sf.write(out / f"{NAME}_noisy.wav", noisy / max(1.0, np.abs(noisy).max() / 0.95), SR, subtype="PCM_16")
(out / f"{NAME}.json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"{NAME}: {t:.1f}초, {len(turns)}차례, 화자 {len(VOICES)}명")
