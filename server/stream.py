"""실시간 스트리밍 전사 세션.

브라우저가 WebSocket으로 16kHz 모노 PCM(int16)을 보내면:
- 받은 오디오는 즉시 recordings/<id>.pcm 에 이어 쓴다 (브라우저/네트워크가 죽어도 그때까지는 남는다)
- 새 오디오가 TICK_SEC 쌓일 때마다 "아직 확정 안 된 구간"을 워커로 다시 전사하고,
  연속 두 번의 결과에서 앞부분이 일치하는 단어만 확정한다 (LocalAgreement 방식).
  일치하지 않는 끝부분은 '임시' 텍스트로 보여주기만 한다.
- 확정된 단어는 쉼(CHUNK_GAP)을 기준으로 발화 단위로 묶고, 발화가 끝나면 화자 임베딩을 뽑아
  온라인 군집화로 [화자 N]을 붙인다. 녹음 종료 후에는 전체를 다시 정밀 처리해서 교체한다.
"""
import asyncio
import io
import os
import re
import threading
import time
import wave
from pathlib import Path

import httpx
import numpy as np

from server import glossary_fix, live_tr, speakers, spk_split, term_match, voices
from server import translate as tr

SR = 16000
CATCH_SEC = 28.0         # 받아쓰기 프로그램이 켜지는 동안 모인 소리는 이만큼씩 쉼에서 끊어 받아쓴다 (Whisper가 한 번에 듣는 30초 안쪽)
GLOSSARY_RETRY_SEC = 60  # 용어집 힌트가 거부되면 이만큼 지난 뒤 다시 써 본다
# 새 오디오가 이만큼 쌓이면 다시 전사. 전사할 때마다 최근 버퍼 전체를 다시 받아쓰므로 GPU 사용량이 이 값에 거의 반비례한다.
# 늘리면 GPU를 덜 쓰는 대신 확정이 늦어진다. 발화 끝 판정(CHUNK_GAP + TICK_SEC)도 그만큼 늦어진다.
# 잡음 섞인 5분 조각 4개에서 1초는 GPU가 따라가지 못해(5분에 250초) 받아쓰기가 밀렸고, 2초가 말 시작→화면 변화
# (중앙 1.7초), CER, 화자 모두 가장 좋으면서 GPU는 30% 덜 썼다. 대신 확정 지연 중앙값이 4.2 → 6.7초 (bench/results/tick2)
TICK_SEC = float(os.environ.get("STREAM_TICK_SEC", "2.0"))
TRIM_SEC = 8.0        # 전사 버퍼가 이보다 길면 마지막 확정 지점까지 잘라낸다
MAX_BUF_SEC = 20.0    # 확정을 못 한 채 버퍼가 이보다 길어지면 끝 FORCE_KEEP_SEC를 빼고 강제 확정
FORCE_KEEP_SEC = 4.0
# 이보다 조용하면 전사하지 않는다 (float -1~1 기준). GPU를 아끼려는 것일 뿐이고 진짜 무음은 Whisper 무음 판정이 거른다.
# 브라우저 자동 음량 조절을 끄고 받으므로 멀리서 들리는 소리(스피커로 튼 영상 등)는 RMS 0.002~0.003 정도로 작다.
# 예전 기준(0.004)에서는 이런 소리를 무음으로 보고 가까이서 말할 때까지 받아쓰지 않았다.
SILENCE_RMS = float(os.environ.get("STREAM_SILENCE_RMS", "0.001"))
CHUNK_GAP = 0.5       # 이만큼 쉬면 발화가 끝난 것으로 본다 (화자 판별 단위)
LINE_GAP = 2.0        # 같은 화자라도 이만큼 쉬면 줄을 나눈다
PEEK_SEC = 1.5        # 발화가 이보다 길어지면 끝나기 전이라도 임시 화자를 표시
MIN_EMBED_SEC = 0.8   # 이보다 짧은 발화는 임베딩이 불안정해서 직전 화자로 본다
# 온라인 화자 판별: 기존 화자 중심과의 코사인 유사도가 이 이상이면 같은 사람으로 본다 (발화 직후의 임시 판단)
SPK_SIM = float(os.environ.get("STREAM_SPK_SIM", "0.55"))
# 발화 하나씩 바로 정하면 같은 사람이 새 화자로 자꾸 생긴다. 이만큼마다(새 발화가 있을 때) 지금까지의 발화 전체를
# 정밀 처리와 같은 방식(평균 연결 군집)으로 다시 묶어 화자 번호를 고친다.
RECLUSTER_SEC = 5.0
# 다시 묶을 때 기준(코사인 거리). 발화 하나를 통째로 임베딩하므로 2초 창을 쓰는 정밀 처리(0.62)보다 엄격하게 둔다.
# 0.62로는 합성 7인 대화가 3명으로 합쳐졌다 (bench/scripts/spk_tune.py로 조정)
SPK_THRESHOLD = float(os.environ.get("STREAM_SPK_THRESHOLD", "0.5"))
# 받아쓰기 방식. rolling: TICK_SEC마다 최근 버퍼를 다시 받아쓰고 두 번 같게 나온 부분을 확정 (기본)
# utterance: 말하는 동안에는 받아쓰지 않고, 쉼이 오면 그 구간만 한 번 받아써서 바로 확정한다. GPU를 훨씬 덜 쓰는 대신
#            말하는 도중에는 글자가 안 뜨므로, SEG_MAX_SEC가 넘은 발화는 짧은 쉼(SEG_CUT_GAP)에서 먼저 잘라 확정한다.
# hybrid: utterance와 같이 확정하고, 말하는 도중에는 워커의 Zipformer(CPU)로 회색 임시 글자를 보여 준다.
MODE = os.environ.get("STREAM_MODE", "rolling")
SEG_END_GAP = 0.5     # utterance: 이만큼 쉬면 발화 끝으로 보고 받아쓴다
SEG_CUT_GAP = 0.2     # utterance: 발화가 SEG_MAX_SEC를 넘으면 이만큼만 쉬어도 잘라서 먼저 받아쓴다
SEG_MAX_SEC = float(os.environ.get("STREAM_SEG_MAX_SEC", "4.0"))
SEG_HARD_SEC = 15.0   # utterance: 쉼 없이 이만큼 이어지면 그냥 자른다
VAD_FRAME = 1600      # 100ms
VAD_RATIO = float(os.environ.get("STREAM_VAD_RATIO", "1.6"))  # utterance: 잡음 바닥의 이 배수보다 크면 말소리
VAD_NOISE = 0.02      # vad_gain: 워커 WORKER_VAD_NOISE와 같은 값
# rolling: 받아쓰기 전에 워커 /vad(Silero)로 버퍼에 말소리가 있는지 본다. 조용한 사무실처럼 RMS로는 무음이 아닌데
# 말이 없는 소리에서 2초마다 Whisper를 돌려 GPU를 녹음 시간의 62% 쓰고 "이 시각 세계였습니다"를 지어냈다.
VAD_SKIP = os.environ.get("STREAM_VAD_SKIP", "1") != "0"
VAD_MIN_SPEECH = 0.2  # 이보다 말소리가 짧으면 말이 없는 것으로 본다(초)
# Silero 기준. 0.5로는 사무실 녹음에서 멀리서 작게 들린 실제 대화(330~360초)까지 건너뛰었다. 정밀 처리와 같은 0.3
VAD_THRESHOLD = 0.3
# 같은 문장이 이 시간 안에 REPEAT_MAX번 확정되면 그다음부터는 지어낸 것으로 보고 버리고 힌트에도 넣지 않는다.
# "네", "네네" 같은 맞장구는 짧아서 REPEAT_MIN_CHARS로 거르지 않는다
REPEAT_WINDOW = 60.0
REPEAT_MAX = 2
REPEAT_MIN_CHARS = 6
SEG_MIN_SEC = 0.8     # utterance: 이보다 짧은 조각은 쉼이 와도 바로 받아쓰지 않고 다음 말과 이어 붙인다 (단 1.5초 넘게 쉬면 받아씀)
# 실시간 번역 녹음(translate): 언어 감지는 Whisper 인코더를 한 번 더 돌려 한 번에 0.36초쯤 든다. 그래서 틱마다 하지 않고
# 쉼(LANG_GAP) 뒤에 새로 시작한 말소리 구간이 LANG_MIN_SEC 이상 쌓였을 때 그 구간만 한 번 감지한다 (차례가 바뀌는 곳).
# 처음에는 발화 시작에 감지해 끝날 때까지 고정했는데, 쉼이 짧은 차례 바뀜에서 다음 사람의 한국어를 영어로 받아쓰게 해
# Whisper가 영어로 번역해 버렸다(3분 시험 31차례 중 4차례)
LANG_GAP = 0.35
LANG_MIN_SEC = 1.0
LANG_SWITCH = float(os.environ.get("STREAM_LANG_SWITCH", "0.75"))  # 직전 언어에서 다른 언어로 바꾸려면 필요한 확률
# 번역 녹음의 받아쓰기 방식 (bench/results/translate). rolling + 쉼 앞 바로 확정 + 말소리 구간마다 언어 감지가 3분 한·영 시험에서
# 가장 좋았다(CER 4.9%, 줄 언어 100%, 말 끝 → 번역 중앙 9.7초). utterance는 구간마다 언어를 감지해도 CER 24%, 번역 13초로 나빴다
TRANSLATE_MODE = os.environ.get("STREAM_TRANSLATE_MODE", "rolling")
PAUSE_COMMIT = 0.45  # 번역 녹음: 이만큼 쉰 곳 앞의 받아쓰기는 두 번 같게 나오기를 기다리지 않고 확정한다
# 번역 녹음: 말소리 뒤에 이만큼 조용하면 말이 끝난 것으로 보고, 다음 틱(최대 2초)을 기다리지 않고 바로 받아써서 확정한다.
# 확인은 EOS_CHECK_SEC마다 워커 /vad(Silero, CPU)로 최근 소리만 본다
EOS_GAP = float(os.environ.get("STREAM_EOS_GAP", "0.6"))
EOS_CHECK_SEC = 0.5
# 다시 받아쓰지 않은 짧은 Apple 조각(REFINE_MIN_SEC 미만)이 신뢰도가 이보다 낮으면 지운다. 다른 언어 말 끝을 억지로
# 받아쓴 것이었다 ("…Thursday instead." 뒤의 "tad"). 진짜 짧은 말은 높았다 ("알겠습니다." 1.0, "One more thing." 0.91)
FRAG_MIN_CONF = 0.5
# 번역 녹음의 다시 받아쓰기 간격. Whisper는 버퍼가 짧아도 30초 창을 통째로 돌려 한 번에 1.5초쯤 GPU를 쓴다. 3.5초로 늘려
# gemma4 몫을 늘려 봤지만 말 끝 → 번역은 줄지 않고(9.2 → 10.0초) 잘린 차례만 늘어서(2 → 5/31) 일반 녹음과 같은 2초로 둔다
TRANSLATE_TICK_SEC = float(os.environ.get("STREAM_TRANSLATE_TICK_SEC", "2.0"))
SCRIPT_SPLIT_GAP = 0.25  # 번역 녹음: 이만큼 쉬고 글자(한글/라틴)가 바뀌면 발화를 나눈다
FINISH_DRAFT_SEC = 5.0  # 녹음을 멈출 때 번역이 없는 발화의 초벌(Apple 번역)을 기다리는 최대 시간(초). 정식 번역은 기다리지 않는다
# 받아쓰기 엔진: apple(워커의 Apple SpeechAnalyzer, Neural Engine) | whisper(rolling, GPU). 고르는 건 app.py.
# 일반 녹음(녹음·요약 탭)도 apple을 쓸 수 있다: 한국어(ko-KR) 하나만 돌리고, 다시 받아쓰기(혼합 방식)는 하지 않는다
# (녹음 뒤 정밀 처리가 whisper로 다시 받아쓰므로). 화자 판별(임베딩)과 말 끝 감지는 번역 녹음과 같다.
# Apple은 언어마다 받아쓰기를 하나씩 동시에 돌려 신뢰도로 고르고(워커 apple_live), 서버는 소리를 넘기고 말 끝을 알려 준다.
# 한·영 31차례 시험에서 말 끝 → 확정 1.4초(Whisper rolling 4.0초), 영어 WER 15%(76%), 줄 언어 100%였다 (bench/results/stt)
# 말소리 뒤 이만큼 조용하면 그 앞까지 확정시킨다. 0.8로 늘리면 실제 대화 CER은 7.0 → 5.9%로 좋아졌지만(문장 중간 쉼에서
# 덜 잘림) 한·영이 번갈아 가는 대화에서 차례가 합쳐져 말 끝 → 확정이 1.7 → 6.9초로 늦었다 (bench/results/apple_app)
APPLE_EOS_GAP = float(os.environ.get("STREAM_APPLE_EOS_GAP", "0.5"))
APPLE_STALL_SEC = 12.0  # 말소리가 이어지는데 Apple이 이만큼 아무것도 안 내면 멈춘 것으로 본다
# 멈추면 먼저 세션을 새로 열어 글이 없는 소리부터 다시 넣는다. APPLE_RETRY_SEC 안에 그 소리의 글이 안 나오거나 APPLE_HOLE_SEC
# 넘게 비면 그 자리부터 Whisper로 받아쓴다. 세 언어 녹음에서 셋째 언어(영어) 말은 Apple 두 엔진이 모두 아무것도 내지 않아
# 새 세션으로도 풀리지 않는다. 새로 연 지 APPLE_AGAIN_SEC 안에 또 멈추면 바로 Whisper로 간다
APPLE_RETRY_SEC, APPLE_HOLE_SEC, APPLE_AGAIN_SEC = 4.0, 5.0, 60.0
# Whisper로 이어 가는 동안 Apple을 뒤에서 다시 들려 본다. 글이 나오면 말이 쉬는 곳에서 돌아간다. 다시 볼 때까지의 시간은 할 때마다
# 두 배(APPLE_BACK_MAX초까지), 한 녹음에 APPLE_BACK_TRIES번까지만 해서 왔다 갔다를 되풀이하지 않는다
APPLE_BACK_SEC, APPLE_BACK_MAX, APPLE_BACK_TRIES = 30.0, 300.0, 12
APPLE_PROBE_SEC = 15.0   # 말이 있는데 이만큼 글이 안 나오면 이번에는 돌아가지 않는다
APPLE_PROBE_IDLE = 45.0  # 그동안 말이 없었으면 여기까지 기다렸다가 다음으로 미룬다
# 작은 소리: 저장하는 소리는 그대로 두고 Whisper·화자에 넘기는 복사본만 천천히 키운다. 말소리(상위 5%)를 GAIN_TARGET에 맞추되
# 잡음 바닥(하위 10%)은 GAIN_NOISE, 배율은 GAIN_MAX를 넘지 않는다. 말소리 찾기(/vad)는 vad_gain으로 이미 크기를 맞춘다.
# Apple에는 기본으로 키우지 않는다: -56dBFS를 26dB 키워도 글이 나아지지 않았다 (실제 녹음과 만든 음성으로 한 번씩 비교)
GAIN_TARGET, GAIN_NOISE, GAIN_MAX, GAIN_STEP_DB = 0.03, 0.003, 20.0, 1.0
APPLE_GAIN = os.environ.get("STREAM_APPLE_GAIN", "0") == "1"
QUIET_ON, QUIET_OFF = 0.005, 0.007  # 말소리(최근 20초의 상위 5%)가 이보다 작으면 "소리가 작아요"를 알린다 (-46dBFS / -43dBFS)
APPLE_EOS_PAD = 0.15    # 말 끝에서 이만큼 뒤까지 확정시킨다 (넣은 데까지 다 확정하면 다음 말 첫 단어가 잘렸다)
# 혼합 방식: 화면에는 Apple 글자를 바로 보여 주고, 발화가 끝나면 그 구간(앞뒤 REFINE_PAD초)만 Whisper turbo로 한 번 다시
# 받아써서 번역 원문으로 쓴다. Apple은 한국어 뒤에 바로 이어지는 영어의 첫 단어를 놓쳐 영어 WER이 30%였다.
# 언어는 Whisper가 후보(언어 쌍) 중에서 고르되, Apple이 고른 언어에서 바꾸려면 REFINE_SWITCH 이상 확신해야 한다.
# Apple 언어를 그대로 주면 영어 WER 13.7%, 0.5로 쉽게 바꾸면 한국어 대화를 영어로 받아써 CER 8.5%, 0.95가 둘 다 좋았다
# (영어 9.9%, 한국어 대화 5.1%, 발화당 1.2초. bench/scripts/refine_lang.py)
# 한·일(+영어)은 모든 발화가 아니라 Apple을 믿기 어려운 발화만 다시 받아쓴다(_apple_sure). 쉼 없이 이어지는 일본어 라디오에서
# Whisper가 발화당 5.2초씩 GPU를 쓰면서 맞은 말까지 틀리게 바꿨다 ("最悪を" → "3奴を"). 남은 오타는 번역하는 gemma가 고친다
APPLE_REFINE = os.environ.get("STREAM_APPLE_REFINE", "1") != "0"
REFINE_PAD = 0.3
REFINE_MIN_SEC = 1.0   # 이보다 짧은 발화는 다시 받아쓰지 않고 Apple 글을 그대로 쓴다
REFINE_SWITCH = 0.95
LANG_PART_SEC = 1.0    # 혼합 방식: 발화 안에서 다른 언어가 이만큼 이어지면 발화를 나눈다
# 한·일 번역: 신뢰도가 낮은 단어 하나가 이만큼 넘게 늘어져 있으면 그 자리는 다른 언어 말을 놓친 것으로 보고 발화를 따로 떼어
# Whisper로 다시 받아쓴다 (언어도 다시 고른다). 한·일 시험에서 Apple 일본어 엔진이 한국어 사이의 일본어 한 차례
# ("海外の注文は約15%上がりました")를 아예 내지 않고, 한국어 엔진이 그 5.7초를 "알"(신뢰도 0.42) 한 단어로 덮었다.
# 그대로 두면 앞뒤 한국어와 한 발화가 되어 한국어로 다시 받아쓰면서 일본어가 사라졌다
STRETCH_SEC = 2.0
STRETCH_CONF = 0.7  # 실제로 한국어 말 3.8초를 "보다"(0.6) 한 단어로 덮은 적도 있었다
# 신뢰도와 상관없이 글자가 초당 이보다 적으면 늘어진 것으로 본다 ("오늘"(0.71)이 일본어 말 6.2초를 덮었다. 보통 말은 초당 4~7자)
STRETCH_RATE = 1.0
# 한·일 번역: 앞뒤 확정 단어 사이가 이만큼 비었는데 그 사이에 말소리가 FILL_MIN_SPEECH초 넘게 있으면, 두 엔진이 모두
# 놓친 말이다 (일본어 엔진이 한국어 바로 뒤 일본어 한 차례를 아예 안 내고, 한국어 엔진도 아무것도 안 낸 적이 있었다).
# 그 구간을 FILL_TEXT 한 단어의 발화로 만들어 Whisper가 언어부터 다시 받아쓰게 한다. 못 받아쓰면 지운다
FILL_GAP = 2.0
FILL_MIN_SPEECH = 1.0
FILL_TEXT = "…"
# 번역 녹음: 같은 화자가 쉼 없이 말해도 이보다 길어지면 줄을 나눈다 (한 줄이 2분 넘게 길어져 번역이 원문과 멀어졌다)
TR_LINE_SEC = 20.0
# 번역 녹음: 이보다 긴 발화는 목소리가 바뀌는 곳에서 나눈다 (spk_split). 글과 번역의 짝이 맞아야 하므로 정식 번역(gemma)을 시작하기
# 전에만 나누고, 정식 번역은 이것을 SPLIT_WAIT초까지만 기다린다 (글과 초벌은 이미 나가 있다)
SPLIT_MIN_SEC = 5.0
SPLIT_WAIT = 3.0
SPK_FINISH_WAIT = 2.0  # 번역 녹음을 멈출 때 남은 화자 붙이기를 기다리는 최대 시간(초)
# 번역 녹음(TongHae 방식): Apple 중간 결과의 글자가 이만큼 그대로면 그 앞까지 확정시킨다. 말 끝(쉼)을 못 찾는 시끄러운 곳에서도
# 번역이 늦지 않게. 짧은 글자(한국어·일본어 4글자 미만, 영어 2단어 미만)는 나중에 지워지는 일이 있어 SHORT_WAIT_SEC까지 기다린다
STABLE_SEC = float(os.environ.get("STREAM_STABLE_MS", "1000")) / 1000
SHORT_WAIT_SEC = 3.0
# 번역 녹음: 말이 끝나고 이만큼 넘게 지난 발화는 화자를 붙이지 않는다 (밀리면 건너뛰고 녹음이 끝난 뒤 정리에 맡긴다)
SPK_LATE_SEC = 10.0
# 녹음 ↔ 번역 전환: 누른 때 앞 SWITCH_BACK초부터 뒤 SWITCH_LOOK초 사이에서 가장 조용한 곳을 경계로 삼는다. 그 앞 소리는 앞 언어로 확정하고,
# 저장된 소리를 그 자리부터 새 언어로 다시 넣는다 (말이 빠지거나 두 번 나오지 않게)
SWITCH_BACK, SWITCH_LOOK = 0.3, 1.5


def norm_word(w: str) -> str:
    return re.sub(r"[^\w]|_", "", w).lower()


_HANGUL = re.compile(r"[가-힣]")
_LATIN = re.compile(r"[A-Za-z]")


_KANA_KANJI = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
SCRIPT_PAIRS = ({"ko", "en"}, {"ko", "ja"}, {"ko", "ja", "en"})  # 글자로 언어를 가릴 수 있는 쌍


def script_lang(text: str, pair: list[str] | None = None) -> str | None:
    """글자로 본 언어. 한국어·영어: 한글이 글자의 30% 이상이면 ko, 라틴 문자만 있으면 en. 한국어·일본어: 한글과
    가나·한자를 비교한다 (일본어 문장 속 영어 약어는 세지 않는다). 글자가 없으면 None.
    Whisper는 한국어로 받아쓰라고 해도 영어 말을 영어로 그대로 적기도 해서, 받아쓸 때 준 언어보다 적힌 글자가 정확하다"""
    h = len(_HANGUL.findall(text))
    if pair is not None and set(pair) == {"ko", "ja", "en"}:
        # 한·일(+영어): 한글 → ko, 가나·한자 → ja, 둘 다 적고 로마자뿐이면 en (일본어·한국어 속 영어 약어는 30% 기준으로 넘긴다)
        k, l = len(_KANA_KANJI.findall(text)), len(_LATIN.findall(text))
        if h + k + l == 0:
            return None
        if h and h >= 0.3 * (h + k + l) and h >= k:
            return "ko"
        if k and k >= 0.3 * (h + k + l):
            return "ja"
        return "en" if l else ("ko" if h else "ja")
    if pair is not None and set(pair) == {"ko", "ja"}:
        k = len(_KANA_KANJI.findall(text))
        if h + k == 0:
            return None
        return "ko" if h and h >= 0.3 * (h + k) else "ja"
    l = len(_LATIN.findall(text))
    if h + l == 0:
        return None
    return "ko" if h and h >= 0.3 * (h + l) else "en"


def wav_bytes(samples: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def pcm_to_wav(pcm_path: Path, wav_path: Path) -> None:
    with wave.open(str(wav_path), "wb") as w, pcm_path.open("rb") as f:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        while chunk := f.read(1 << 20):
            w.writeframes(chunk)


class OnlineSpeakers:
    """발화 임베딩을 하나씩 받아 가장 가까운 화자 중심에 붙이거나 새 화자를 만든다."""

    def __init__(self, max_speakers: int = 0, sim: float = SPK_SIM):
        self.sim = sim
        self.centroids: list[np.ndarray] = []
        self.counts: list[int] = []
        self.max = max_speakers

    def _best(self, emb: np.ndarray) -> tuple[int, float]:
        sims = [float(c @ emb) for c in self.centroids]
        i = int(np.argmax(sims))
        return i, sims[i]

    def peek(self, emb: np.ndarray) -> int:
        if not self.centroids:
            return 1
        i, sim = self._best(emb)
        return i + 1 if sim >= self.sim or (self.max and len(self.centroids) >= self.max) else len(self.centroids) + 1

    def reset(self, centroids: list[np.ndarray], counts: list[int]) -> None:
        # 전체를 다시 묶은 결과로 화자 중심을 바꾼다 (번호 = 목록 순서 + 1)
        self.centroids = [c / np.linalg.norm(c) for c in centroids]
        self.counts = [min(n, 30) for n in counts]

    def assign(self, emb: np.ndarray) -> int:
        if self.centroids:
            i, sim = self._best(emb)
            if sim >= self.sim or (self.max and len(self.centroids) >= self.max):
                n = self.counts[i]
                c = self.centroids[i] * n + emb
                self.centroids[i] = c / np.linalg.norm(c)
                self.counts[i] = min(n + 1, 30)  # 최근 발화도 반영되게 가중치 상한
                return i + 1
        self.centroids.append(emb)
        self.counts.append(1)
        return len(self.centroids)


class StreamSession:
    def __init__(self, rec_id: str, pcm_path: Path, worker_url: str, num_speakers: int = 0,
                 spk_sim: float = 0.0, glossary: str = "", terms: list[dict] | None = None, record_only: bool = False,
                 translate: list[str] | None = None, engine: str = "whisper", tr_glossary: bool = True,
                 refine: bool | None = None, people: dict | None = None, notes: bool = False):
        self.glossary = glossary
        # notes: 회의 녹음. 번역 녹음과 같은 길(Apple 받아쓰기, 1초 그대로면 확정, 화자는 확정 뒤 CPU로)로 받아쓰고,
        # translate에는 회의 언어(["ko"], ["ko", "ja"] …)를 준다. 한국어 발화는 받아쓰기만, ja/en 발화만 한국어로 번역한다
        self.notes = notes
        foreign = bool(translate) and any(x != "ko" for x in translate)
        # 받아쓰기 엔진. apple이 실패하면 녹음 중에 whisper(rolling)로 바꾸고 engine_note에 까닭을 남긴다.
        # 저전력(녹음만)은 받아쓰기를 하지 않으니 언제나 whisper로 둔다 (정밀 처리만)
        self.engine = "whisper" if record_only else engine
        # Apple 받아쓰기에 띄울 언어: 일반 녹음은 한국어 하나. 한·일(+영어)는 ko·ja 두 엔진만 띄우고 Apple 글을
        # 믿기 어려운 발화를 Whisper로 다시 받아쓰는 것(언어를 ko/ja/en에서 고름)과 빈 구간 채우기로 알아듣는다. Apple 엔진은
        # 언어마다 도우미가 녹음 내내 소리를 듣고 있어 셋째 엔진은 녹음 내내 부담이 는다
        self.apple_langs = (translate[:2] if translate and len(translate) > 2 else translate) or ["ko"]
        self.engine_note: str | None = None
        self.apple_open = False
        self.apple_done = False            # 녹음 끝에 세션을 닫았다 (그 뒤 늦게 도는 틱이 세션을 다시 열지 않게)
        self.apple_pending = bytearray()   # 아직 워커에 넘기지 않은 소리
        self.apple_eos_at = 0.0            # 마지막으로 확정시킨 말 끝 (오디오 초)
        self.apple_close_at: float | None = None  # 이 말 끝까지 확정되면 발화를 닫는다
        self.apple_out_at = 0.0            # Apple이 마지막으로 글자를 낸 때 (오디오 초)
        self.apple_eos_checked = 0.0
        self.apple_quiet_at = 0.0          # 마지막으로 말소리가 없던 때 (오디오 초). 쉬던 동안은 멈춘 시간으로 세지 않는다
        self.apple_safe = 0.0              # 여기까지는 받아쓸 말이 남아 있지 않다 (오디오 초)
        self.apple_redo: dict | None = None  # 세션을 새로 열고 지켜보는 중 {cut: 다시 넣기 시작한 곳, at: 새로 연 때}
        self.apple_redo_at = -1e9
        self.apple_want = False            # Apple이 멈춰 Whisper로 왔다: 되면 돌아간다
        self.apple_back_at = 0.0           # 다음에 Apple을 다시 들려 볼 때 (오디오 초)
        self.apple_tries = 0
        self.probe: dict | None = None     # Whisper로 받아쓰면서 Apple을 다시 들려 보는 중 {at, ok}
        self.gain, self.gain_at = 1.0, 0.0
        self.quiet = False                 # 말소리가 작다 (화면 안내)
        self.next_start: float | None = None  # 지금 닫는 발화 바로 뒤에 이어지는 단어의 시작 (알 때만)
        # 혼합 방식 (Apple일 때만). 번역 녹음은 쓰지 않는다: Whisper가 GPU를 두고 번역 모델과 다퉈 번역이 늦었다
        self.refine = False if translate else APPLE_REFINE if refine is None else refine
        # 실시간 번역 녹음: 언어 쌍(예: ["ko", "en"]). None이면 일반 녹음이고 아래 번역 관련 상태는 쓰지 않는다
        self.langs = translate
        # 녹음(notes)과 번역(translate) 화면을 오갈 수 있다. notes는 한 번이라도 녹음 화면이었으면 참이고, 그러면 끝난 뒤 회의로 처리한다
        self.view = "record" if record_only else "notes" if notes or not translate else "translate"
        self.want: dict | None = None      # 아직 받아쓰기에 적용하지 않은 전환 {at, view, langs, engine, note, glossary}
        self.all_langs = list(translate or ["ko"])  # 이 녹음에서 쓴 언어 모두
        self.modes = [[0.0, self.view]]    # 언제부터 어느 화면이었나
        self.text_from = 0.0               # 글 없이 녹음만 하다가 번역을 켠 때 (그 앞은 글이 없다)
        self.terms = terms or []
        self.apple_t0 = 0.0                # 지금 Apple 세션이 시작한 때 (오디오 초). 워커가 주는 시각은 여기서부터 센다
        self.lang_cur = translate[0] if translate else "ko"  # 직전 언어 (감지가 흔들리면 이어받는다)
        self.lang_span = -1.0                                 # rolling: 마지막으로 언어를 감지한 말소리 구간의 시작(초)
        self.eos_checked = 0                                  # 말 끝 확인을 마지막으로 한 지점 (절대 샘플 수)
        self.draft = {"src": "", "tr": ""}                    # 말하는 중인 문장과 그 초벌 번역
        self.draft_off = not foreign                          # 워커에 초벌 번역 모델이 없으면 끈다
        self.tick_sec = TRANSLATE_TICK_SEC if translate else TICK_SEC
        # 번역은 TongHae 방식 (server/live_tr.py): 한국어로만, 한 줄씩, 이 맥의 번역 모델 하나로
        self.translator = (None if tr.BACKEND == "off" else live_tr.LiveTranslator()) if foreign else None
        # 이번 문장에서 걸린 용어만 번역에 넣는다 (server/term_match.py). 용어집을 끈 녹음은 금액과 숨은 뜻만
        self.matcher = term_match.Matcher((terms or []) if tr_glossary else []) if foreign else None
        self.foreign = foreign
        # 등록한 목소리 (이름 → 평균 특징). 있으면 번역 녹음의 화자를 그 목소리와 견주어 붙인다. 번호 1..n이 이 사람들이다
        self.people = people or {}
        self.voice_names = list(self.people)
        self.voice_mat = np.stack([voices.unit(v) for v in self.people.values()]) if self.people else None
        self.names: dict[int, str] = {}     # 화면에 보일 이름 (번호 → 등록한 이름)
        self.spk_off = False                # 워커의 화자 모델이 CPU가 아니면 실시간 화자를 붙이지 않는다
        self.stable = {"text": "", "at": 0.0, "sent": False}  # Apple 중간 결과가 그대로인 동안
        self.tr_queue: asyncio.Queue | None = None
        self.tr_task: asyncio.Task | None = None
        self.tr_dirty = False  # 번역이 새로 붙어 화면에 보낼 것이 있다
        self.tr_stats = {"count": 0, "errors": 0, "lags": [], "secs": [], "waits": [], "runs": [], "lang_detects": 0}
        # 한·일(+영어): Apple 글을 믿을 만하면 Whisper로 다시 받아쓰지 않고 바로 번역한다 (_apple_sure). 한·영은 발화마다
        # 다시 받아쓴다
        # 번역 녹음: 글과 초벌을 먼저 내보내고 화자는 따로, 발화 순서대로 붙인다 (_speaker_loop)
        self.spk_queue: asyncio.Queue | None = None
        self.spk_task: asyncio.Task | None = None
        self.peek_task: asyncio.Task | None = None
        self.refine_jobs: dict[str, asyncio.Task] = {}  # 워커에 맡긴 다시 받아쓰기 (이름 → 일). 종료하면 멈추게 한다
        self.closing = False  # 종료를 눌렀다: 새로 다시 받아쓰거나 정식 번역을 맡기지 않는다
        # 가볍게(번역 속도 우선, 한·일(+영어)만, 녹음 중에도 켜고 끔): Whisper 다시 받아쓰기·빈 구간 채우기·늘어진 단어 떼기와
        # 말하는 중 초벌을 끄고 Apple 글만으로 번역한다. gemma가 GPU를 혼자 쓴다. 밀림 방지가 미룬 줄의 초벌만 만든다
        self.light = False
        # 저전력 모드: 오디오만 저장하고 받아쓰기·화자 판별은 전혀 하지 않는다 (멈춘 뒤 정밀 처리만)
        self.record_only = record_only
        # 받아쓰기 프로그램(워커)은 쓸 때만 켜진다. 준비될 때까지는 소리만 저장하고 모아 두었다가 앞에서부터 받아쓴다 (app.wake_worker)
        self.ready = record_only
        self.worked = False                 # 한 번이라도 준비됐나
        self.wake_failed = False
        self.wake_task: asyncio.Task | None = None
        self.gone = threading.Event()       # 녹음이 끝나 더 기다리지 않는다
        self.backlog = False                # Whisper: 모인 소리를 아직 다 받아쓰지 않았다
        self.warm_task: asyncio.Task | None = None
        self.mt_task: asyncio.Task | None = None
        self.glossary_off_until = 0.0  # 용어집 힌트가 대화와 맞지 않아 잠시 끈 경우, 다시 써 볼 시각(초)
        self.id = rec_id
        self.pcm_path = pcm_path
        self.worker_url = worker_url
        self.pcm = pcm_path.open("ab")
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5))
        self.lock = asyncio.Lock()

        self.audio = np.zeros(0, dtype=np.float32)  # buf_start 이후, 아직 버리지 않은 오디오
        self.buf_start = 0.0                          # self.audio[0]의 절대 시각(초)
        self.total = 0                                # 지금까지 받은 샘플 수
        self.last_tick_total = 0

        self.prev_hyp: list[dict] = []     # 지난번 전사의 미확정 단어 (절대 시각)
        self.committed: list[dict] = []    # 확정된 단어 전체 (n-gram 중복 제거용으로 끝부분만 본다)
        self.committed_end = 0.0
        self.open_utt: list[dict] = []     # 확정됐지만 화자 판별 전인 현재 발화
        self.open_speaker: int | None = None
        self.lines: list[dict] = []        # 화자가 정해진 줄 {speaker, start, end, text}
        self.dirty_from: int | None = None  # 클라이언트에 다시 보내야 할 첫 줄 번호
        self.tentative = ""
        self.tentative_lang: str | None = None  # Apple: 말하는 중인 글의 언어 (워커가 고른 것)
        self.tentative_conf: float | None = None  # Apple: 그 글 가운데 확정 조각의 신뢰도 (모르면 None)
        self.tentative_sure = True  # Apple: 워커가 임시 글의 언어를 확실히 골랐나 (말 첫머리에 두 엔진이 비슷하면 아님)
        self.speakers = OnlineSpeakers(num_speakers, spk_sim or SPK_SIM)
        self.num_speakers = num_speakers
        self.utts: list[dict] = []          # 화자를 정한 발화 {start, end, text, emb(없으면 None), speaker}
        self.last_recluster = 0.0
        self.reclustered_n = 0
        self.last_speaker: int | None = None
        self.stats = {"ticks": 0, "vad_skips": 0, "repeat_drops": 0, "stt_sec": 0.0, "embeds": 0, "errors": 0, "reclusters": 0, "relabels": 0,
                      "recluster_sec": 0.0, "recluster_max_sec": 0.0}
        # utterance 방식: 소리 크기로 말소리/쉼을 나눈다. 잡음 바닥은 최근 100ms RMS들의 하위 10%로 계속 추정한다
        self.mode = TRANSLATE_MODE if translate else MODE
        self.vad_rms: list[float] = []      # 최근 30초의 100ms RMS
        self.vad_pos = 0                    # 다음에 볼 샘플 위치 (절대 샘플 수)
        self.seg_start: float | None = None  # 아직 받아쓰지 않은 말소리 구간의 시작(초)
        self.last_voice = 0.0               # 마지막으로 말소리가 있던 100ms 프레임의 끝(초)
        self.last_cut = 0.0                 # 마지막으로 받아쓴 구간의 끝(초). 다음 구간은 이보다 앞으로 넓히지 않는다
        self.zip_pos = 0                    # hybrid: Zipformer에 보낸 데까지 (절대 샘플 수)
        self.zip_reset = True               # hybrid: 다음에 보낼 때 Zipformer 스트림을 새로 시작한다
        self.fix_cands = glossary_fix.candidates(terms or [])  # 임시 글자의 한글 용어를 용어집 표기로 고칠 후보
        self.last_error: str | None = None
        # 녹음 전체의 100ms RMS (최근 5분). 워커가 무음에서 지어낸 조각을 가려낼 때 쓰는 VAD 음량 기준(vad_gain)을 만든다.
        # 조각 하나만 보고 소리를 키우면 무음뿐인 조각에서 잡음이 말소리로 커진다
        self.level: list[float] = []
        self.activity = "listening" if record_only else "preparing"  # 화면 표시용: preparing(워커를 켜는 중) | offline(못 켰다, 녹음만) | listening(시작) | transcribing(말이 있어 받아쓰는 중) | silence(조용함)
        self.sent_log: list[tuple[float, str, str]] = []  # 확정된 문장 (끝 시각, 정규화 글자, 원래 글자): 반복 거르기용
        self.level_carry = np.zeros(0, dtype=np.float32)
        # 소리가 정확히 0으로 들어온 구간(초). 안드로이드 브라우저는 화면이 꺼지면 마이크를 막고 0을 보낸다.
        # 진짜 조용한 방도 잡음이 있어 정확히 0이 되지는 않으므로, 1초 넘게 이어지면 "녹음이 멈춘 구간"으로 본다
        self.zero_from: int | None = None
        self.muted: list[list[float]] = []
        # 페이지가 다시 불러와져 이어 붙인 지점: 그 사이 소리는 아예 없다 {at(초), lost(초, 대략)}
        self.gaps: list[dict] = []

    # ---------- 오디오 입력 ----------
    def feed(self, data: bytes) -> None:
        if len(data) % 2:
            data = data[:-1]
        self.pcm.write(data)
        if self.engine == "apple" or self.probe:
            self.apple_pending += data
        x = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        if len(x) and not np.any(x):
            if self.zero_from is None:
                self.zero_from = self.total
        elif len(x):
            self._close_zero()
        self.audio = np.concatenate([self.audio, x])
        self.total += len(x)
        y = np.concatenate([self.level_carry, x])
        n = len(y) // VAD_FRAME
        if n:
            self.level = (self.level + np.sqrt(np.mean(y[: n * VAD_FRAME].reshape(n, VAD_FRAME) ** 2, axis=1)).tolist())[-3000:]
        self.level_carry = y[n * VAD_FRAME:]
        if self.now - self.gain_at >= 1.0:
            self._level_check()

    def _level_check(self) -> None:
        """1초마다: 복사본을 키울 배율을 조금씩 옮기고, 말소리가 작은지 본다"""
        sec, self.gain_at = min(10.0, self.now - self.gain_at), self.now
        if len(self.level) < 50:  # 5초 미만
            return
        loud, floor = (max(float(np.percentile(self.level, p)), 1e-6) for p in (95, 10))
        want = 1.0
        if loud >= 2 * floor:  # 잡음뿐이면 키우지 않는다
            want = max(1.0, min(GAIN_TARGET / loud, GAIN_NOISE / floor, GAIN_MAX))
        step = 10 ** (GAIN_STEP_DB * sec / 20)
        self.gain = min(max(want, self.gain / step), self.gain * step)
        recent = float(np.percentile(self.level[-200:], 95))
        if self.activity == "transcribing" and recent < QUIET_ON:
            self.quiet = True
        elif recent > QUIET_OFF or self.activity != "transcribing":
            self.quiet = False

    def _louder(self, x: np.ndarray) -> np.ndarray:
        return x if self.gain <= 1.0 else np.clip(x * self.gain, -1.0, 1.0)

    def _silence_rms(self) -> float:
        """전사를 건너뛸 크기. 전체가 작게 들어온 녹음은 잡음 바닥에 맞춰 낮춘다 (말인지는 그다음 /vad가 가른다)"""
        if len(self.level) < 50:
            return SILENCE_RMS
        return min(SILENCE_RMS, 1.5 * float(np.percentile(self.level, 10)))

    def _close_zero(self) -> None:
        if self.zero_from is not None and self.total - self.zero_from >= SR:
            self.muted.append([round(self.zero_from / SR, 1), round(self.total / SR, 1)])
        self.zero_from = None

    def muted_spans(self) -> list[list[float]]:
        """0으로 들어온 구간(지금 이어지는 것 포함)"""
        cur = [[round(self.zero_from / SR, 1), round(self.now, 1)]] if self.zero_from is not None and self.total - self.zero_from >= SR else []
        return self.muted + cur

    def vad_gain(self) -> float:
        """워커 hallucination.speech_spans와 같은 식: 큰 소리는 0.1로, 잡음 바닥은 VAD_NOISE를 넘지 않게. 0이면 워커가 조각에서 잰다."""
        if len(self.level) < 50:  # 5초 미만
            return 0.0
        return min(0.1 / max(float(np.percentile(self.level, 95)), 1e-5),
                   VAD_NOISE / max(float(np.percentile(self.level, 10)), 1e-5), 100.0)

    @property
    def now(self) -> float:
        return self.total / SR

    def read_range(self, start: float, end: float) -> np.ndarray:
        # 화자 판별용 오디오는 디스크의 PCM에서 읽는다 (전사 버퍼는 이미 잘려 나갔을 수 있다)
        self.pcm.flush()
        with self.pcm_path.open("rb") as f:
            f.seek(int(start * SR) * 2)
            data = f.read(int((end - start) * SR) * 2)
        return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0

    def start_listening(self) -> None:
        """워커가 준비됐다"""
        self.ready = self.worked = self.backlog = True
        self.wake_failed, self.last_error, self.activity = False, None, "listening"
        if self.foreign:
            self._warm()

    def _warm(self) -> None:
        if self.translator is None:  # 번역 모델이 꺼져 있으면 Apple 번역을 쓴다
            self.mt_task = asyncio.create_task(self._warm_mt())
        elif self.warm_task is None or self.warm_task.done():
            self.warm_task = asyncio.create_task(self.translator.warmup())

    # ---------- 워커 호출 ----------
    async def _transcribe(self, samples: np.ndarray, lang_from: float = 0.0, detect: bool = False) -> dict:
        """detect: 번역 녹음에서 언어를 새로 감지한다 (모인 소리를 조각마다 받아쓸 때)"""
        # 힌트 = 용어집 + 직전에 확정된 말 끝부분. Whisper는 힌트의 뒤쪽 약 220토큰만 쓰므로
        # 용어집이 잘리지 않게 직전 문맥은 짧게 둔다.
        lang = {"language": "ko"}
        recent = self.committed[-20:]
        if self.langs and self.mode == "rolling" and not detect:
            lang = {"language": self.lang_cur}  # 언어는 _lang_check가 말소리 구간마다 정해 둔다
            recent = [w for w in recent if w.get("lang", self.lang_cur) == self.lang_cur]
        elif self.langs:
            # lang_from: 이 시각(samples 기준, 초)부터가 아직 확정 안 된 소리. 언어는 그 부분으로 감지한다
            # utterance·hybrid: 쉼으로 자른 구간마다 언어를 감지한다 (구간 하나는 보통 한 사람의 한 언어)
            lang = {"language": "auto", "languages": ",".join(self.langs), "lang_prev": self.lang_cur,
                    "lang_from": f"{lang_from:.2f}", "lang_switch": str(LANG_SWITCH)}
            # 다른 언어로 확정된 말은 힌트로 주지 않는다 (힌트 언어로 끌려가 번역하듯 받아쓴다). 언어는 아직 모르니 직전 언어 기준
            recent = [w for w in recent if w.get("lang", self.lang_cur) == self.lang_cur]
        tail = "".join(w["word"] for w in recent).strip()
        for raw in self._repeated():  # 지어낸 반복 문장이 힌트로 다시 들어가 같은 문장을 부르지 않게
            tail = tail.replace(raw, "")
        tail = re.sub(r" +", " ", tail).strip()[-80:]
        glossary = self.glossary if self.now >= self.glossary_off_until else ""
        prompt = f"{glossary} {tail}".strip()
        r = await self.http.post(
            f"{self.worker_url}/transcribe",
            files={"audio": ("buf.wav", wav_bytes(self._louder(samples)), "audio/wav")},
            data={**lang, "word_timestamps": "true", "initial_prompt": prompt, "priority": "live",
                  "vad_gain": f"{self.vad_gain() / self.gain:.4f}"},
        )
        r.raise_for_status()
        out = r.json()
        # GPU에서 실제로 받아쓴 시간 (stt_sec는 GPU 차례를 기다린 시간까지 든 응답 시간)
        self.stats["stt_gpu_sec"] = round(self.stats.get("stt_gpu_sec", 0.0) + (out.get("timing") or {}).get("stt", 0.0), 3)
        if self.langs:
            got = out.get("language") if out.get("language") in self.langs else self.lang_cur
            out["language"] = self.lang_cur = got
            if out.get("language_probs") is not None:
                self.tr_stats["lang_detects"] += 1
        # 워커가 힌트를 거부했다(힌트 때문에 엉뚱한 말이 나와 힌트 없이 다시 받아씀) = 용어집이 지금 대화 주제와 다르다.
        # 매 틱마다 두 번씩 받아쓰면 실시간이 밀리므로 한동안 용어집 없이 직전 문맥만 힌트로 준다.
        if glossary and out.get("prompt_rejected"):
            self.glossary_off_until = self.now + GLOSSARY_RETRY_SEC
        return out

    async def _embed(self, samples: np.ndarray) -> np.ndarray:
        r = await self.http.post(
            f"{self.worker_url}/embed",
            files={"audio": ("utt.wav", wav_bytes(self._louder(samples)), "audio/wav")},
            data={"priority": "live", **({"cpu_only": "true"} if self.langs else {})},  # 번역 녹음은 GPU 차례에 넣지 않는다
        )
        if r.status_code == 409 and self.langs:
            self.spk_off = True
        r.raise_for_status()
        self.stats["embeds"] += 1
        return np.asarray(r.json()["embedding"], dtype=np.float32)

    def _repeated(self, norm: bool = False) -> set[str]:
        """최근 REPEAT_WINDOW 안에 REPEAT_MAX번 이상 확정된 문장 (norm이면 정규화 글자, 아니면 원래 글자)."""
        recent = [x for x in self.sent_log if x[0] > self.now - REPEAT_WINDOW]
        counts: dict[str, int] = {}
        for _, n, _ in recent:
            counts[n] = counts.get(n, 0) + 1
        return {(x[1] if norm else x[2]) for x in recent if counts[x[1]] >= REPEAT_MAX}

    async def _speech_spans(self, samples: np.ndarray) -> list[tuple[float, float]] | None:
        """워커 /vad로 말소리 구간(초, samples 기준). 실패하면 None (그때는 그냥 받아쓴다)."""
        try:
            r = await self.http.post(f"{self.worker_url}/vad",
                                     files={"audio": ("buf.wav", wav_bytes(samples), "audio/wav")},
                                     data={"gain": f"{self.vad_gain():.4f}", "threshold": str(VAD_THRESHOLD)}, timeout=5)
            r.raise_for_status()
            spans = r.json().get("spans")
            return None if spans is None else [(a, b) for a, b in spans]
        except Exception:
            return None

    async def _lang_check(self, buf: np.ndarray, start: float, spans: list[tuple[float, float]]) -> None:
        """번역 녹음(rolling): 쉼 뒤에 새로 시작한 말소리 구간이 있으면 그 구간의 언어를 감지한다. 언어가 바뀌었으면
        앞사람 말(지난 받아쓰기 중 그 구간 앞부분)은 원래 언어로 확정하고, 버퍼를 새 구간부터 새 언어로 받아쓰게 자른다.
        한 버퍼를 한 언어로 받아쓰면 다른 언어 부분은 Whisper가 그 언어로 번역해 버린다."""
        s_rel = spans[0][0] if spans[0][0] >= LANG_GAP else None  # 버퍼 앞이 조용하면 첫 구간도 새 구간
        for (_, b0), (a1, _) in zip(spans, spans[1:]):
            if a1 - b0 >= LANG_GAP:
                s_rel = a1
        if s_rel is None:
            return
        s_abs = start + s_rel
        if s_abs <= self.lang_span + 0.05 or len(buf) / SR - s_rel < LANG_MIN_SEC:
            return
        try:
            r = await self.http.post(f"{self.worker_url}/lang",
                                     files={"audio": ("seg.wav", wav_bytes(buf[int(s_rel * SR):]), "audio/wav")},
                                     data={"languages": ",".join(self.langs), "prev": self.lang_cur,
                                           "switch": str(LANG_SWITCH), "priority": "live"})
            r.raise_for_status()
        except httpx.HTTPError as e:
            print(f"[voice-notes] {self.id} 언어 감지 실패: {e}")
            return
        self.lang_span = s_abs
        self.tr_stats["lang_detects"] += 1
        lang = r.json()["language"]
        if lang not in self.langs or lang == self.lang_cur:
            return
        self.tr_stats["lang_switches"] = self.tr_stats.get("lang_switches", 0) + 1
        keep = [w for w in self.prev_hyp if w["end"] <= s_abs + 0.2]
        await self._commit([{k: w[k] for k in ("start", "end", "word", "lang") if k in w} for w in keep])
        self.prev_hyp, self.tentative = [], ""
        if self.open_utt:
            await self._close_utterance()
        cut_at = max(self.buf_start, s_abs - 0.2)
        cut = int((cut_at - self.buf_start) * SR)
        self.audio = self.audio[cut:]
        self.buf_start += cut / SR
        self.committed_end = max(self.committed_end, cut_at)
        self.lang_cur = lang

    async def _speech_ended(self, new: int) -> bool:
        """번역 녹음: 지난 틱 뒤로 말소리가 있었고 지금 EOS_GAP 넘게 조용한가 (그러면 틱을 앞당긴다).
        아직 확정 안 된 말이 있을 때만, EOS_CHECK_SEC마다 최근 2.5초만 본다"""
        if new < EOS_GAP * SR or self.total - self.eos_checked < EOS_CHECK_SEC * SR:
            return False
        if not self.prev_hyp and new < SR:  # 받아쓴 것도 없고 새 소리도 짧으면 볼 것이 없다
            return False
        self.eos_checked = self.total
        tail = self.audio[-int(2.5 * SR):]
        spans = await self._speech_spans(tail)
        if not spans:
            return False
        silent = len(tail) / SR - spans[-1][1]
        since = len(tail) / SR - new / SR  # 지난 틱이 본 끝 (tail 기준)
        return silent >= EOS_GAP and spans[-1][1] > since - 0.3

    async def _pause_commit(self, start: float, prev_end: float, spans: list[tuple[float, float]]) -> bool:
        """번역 녹음(rolling): 지난 받아쓰기(prev_hyp) 안에 쉼(PAUSE_COMMIT)이 있으면 그 앞 단어를 바로 확정하고 발화를 닫는다.
        보통은 다음 틱 결과와 같아야 확정(+2초)하고 그 뒤 쉼을 보고 발화를 닫아(+2초) 번역이 말 끝 7~9초 뒤에야 떴다.
        prev_end: 지난 받아쓰기가 본 소리의 끝(절대 초). 쉼이 그 안에 있어야 앞 단어가 잘리지 않은 것이다"""
        gaps = [start + b0 for (_, b0), (a1, _) in zip(spans, spans[1:]) if a1 - b0 >= PAUSE_COMMIT]
        if spans and prev_end - (start + spans[-1][1]) >= PAUSE_COMMIT:
            gaps.append(start + spans[-1][1])
        gaps = [g for g in gaps if self.committed_end < g <= prev_end]
        if not gaps or not self.prev_hyp:
            return False
        g = gaps[-1]
        done = [w for w in self.prev_hyp if w["end"] <= g + 0.15]
        if not done:
            return False
        self.stats["fast_closes"] = self.stats.get("fast_closes", 0) + 1
        await self._commit([{k: w[k] for k in ("start", "end", "word", "lang") if k in w} for w in done])
        self.prev_hyp = self.prev_hyp[len(done):]
        if self.open_utt:
            await self._close_utterance()
        return True

    # ---------- 녹음 ↔ 번역 전환 ----------
    def request_mode(self, view: str, langs: list[str], engine: str = "whisper", note: str | None = None, glossary: bool = True,
                     at: float | None = None) -> bool:
        """화면을 바꾼다. 소리 저장은 그대로 이어지고, 받아쓰기는 곧 조용한 곳에서 새 언어로 갈아탄다 (_switch).
        빠르게 여러 번 누르면 마지막 것만 남는다. 녹음만 하던 중이면 지금부터 글을 받아쓴다: 참이면 부른 쪽이 워커를 켠다"""
        want = {"at": self.now if at is None else at, "view": view, "langs": list(langs), "engine": engine, "note": note, "glossary": glossary}
        if self.record_only:
            if view != "translate":
                return False
            self.record_only, self.ready, self.notes = False, False, True
            self.engine, self.engine_note = engine, note
            self.text_from = self.apple_t0 = self.buf_start = self.committed_end = self.last_cut = self.now
            self.audio, self.apple_pending = np.zeros(0, dtype=np.float32), bytearray()
            self.last_tick_total = self.vad_pos = self.total
            self.activity = "preparing"
            self._set_mode(want)
            return True
        self.want = None if (view, list(langs)) == (self.view, self.langs) else want
        return False

    @property
    def shown(self) -> str:
        """화면에 보일 모드 (받아쓰기가 아직 안 갈아탔어도 누른 대로)"""
        return self.want["view"] if self.want else self.view

    @property
    def shown_langs(self) -> list[str]:
        return (self.want["langs"] if self.want else self.langs) or ["ko"]

    def translating(self) -> bool:
        """번역 모델을 쓰고 있거나 곧 쓰나 (앞서 들어온 번역이 남아 있으면 녹음 화면으로 돌아온 뒤에도)"""
        return self.foreign or any(x != "ko" for x in (self.want or {}).get("langs", [])) \
            or self.translator is not None and any(u.get("tr") is None for u in self.utts)

    def _set_mode(self, want: dict) -> None:
        """받아쓰기 언어와 번역을 새 화면에 맞춘다. 앞서 나온 글과 번역, 기다리던 번역은 그대로 둔다"""
        langs = want["langs"]
        self.view, self.langs, self.lang_cur = want["view"], langs, "ko"
        self.notes = self.notes or self.view == "notes"
        self.apple_langs = langs[:2]
        self.all_langs = [x for x in ("ko", "ja", "en") if x in self.all_langs or x in langs]
        self.modes.append([round(want["at"], 1), self.view])
        self.mode, self.tick_sec, self.refine, self.lang_span = TRANSLATE_MODE, TRANSLATE_TICK_SEC, False, -1.0
        self.foreign = any(x != "ko" for x in langs)
        self.draft = {"src": "", "tr": ""}
        if self.foreign:
            self.draft_off = False
            self.matcher = term_match.Matcher(self.terms if want["glossary"] else [])
            if self.translator is None and tr.BACKEND != "off":
                self.translator = live_tr.LiveTranslator()
            if self.ready:
                self._warm()
        if self.want is want:
            self.want = None

    def _quiet_point(self, at: float) -> float:
        """at 앞뒤에서 가장 조용한 0.2초의 가운데 (오디오 초)"""
        a = max(0.0, at - SWITCH_BACK)
        x = self.read_range(a, at + SWITCH_LOOK)
        n, hop = int(0.2 * SR), int(0.05 * SR)
        if len(x) <= n:
            return at
        rms = [float(np.mean(x[i:i + n] ** 2)) for i in range(0, len(x) - n, hop)]
        return a + (int(np.argmin(rms)) * hop + n / 2) / SR

    async def _switch(self) -> bool:
        """누른 전환을 받아쓰기에 적용한다. 아직이면 False (다음 틱에 다시)"""
        w = self.want
        if self.now < w["at"] + SWITCH_LOOK:
            return False
        async with self.lock:
            if self.want is not w:
                return False
            if self.engine != "apple":
                return await self._switch_whisper(w)
            cut = max(self._quiet_point(w["at"]), self.apple_t0, self.committed_end)
            self.apple_redo = None
            if not self.apple_open and cut - self.apple_t0 <= 0.3:
                cut = self.apple_t0  # 아직 받아쓴 것이 없다: 처음부터 새 언어로
            sent = self.total - len(self.apple_pending) // 2   # 워커에 넘긴 데까지 (샘플)
            rest = max(0, int(cut * SR) - sent) * 2
            if self.apple_open or cut > self.apple_t0:
                if not self.apple_open and not await self._apple_start():
                    return False  # Whisper로 바뀌었다: 다음 틱에 그 방식으로 갈아탄다
                if rest > 10 * SR * 2:
                    # 워커가 켜지는 동안 모인 소리가 길다: 닫을 때 다 못 받아쓰지 않게, 경계까지 먼저 넣고 받아쓸 틈을 준다
                    w["drain"] = time.monotonic() + 1 + rest / (2 * SR) * 0.15
                body, self.apple_pending = bytes(self.apple_pending[:rest]), self.apple_pending[rest:]
                if time.monotonic() < w.get("drain", 0):
                    try:
                        r = await self.http.post(f"{self.worker_url}/live/{self.id}/audio", content=body, params={"finalize": 0}, timeout=30)
                        r.raise_for_status()
                    except httpx.HTTPError as e:
                        await self._apple_fallback(f"Apple 받아쓰기 연결이 끊겼어요: {e}")
                        return False
                    await self._apple_commit(r.json()["segments"])
                    return True  # 경계 뒤의 소리는 아직 넣지 않는다
                res = await self._apple_close(body)
                await self._apple_commit(res["segments"], before=cut)
                if res.get("cut"):  # 마지막 글을 받지 못했다: 확정된 데부터 새 세션에 다시 넣는다
                    cut = max(self.apple_t0, self.committed_end)
            self.tentative, self.tentative_lang = "", None
            if self.open_utt:
                await self._close_utterance()
            if w["engine"] == "whisper":  # 새 언어의 Apple 언어팩이 없다
                self.engine, self.engine_note = "whisper", w["note"]
                self.audio, self.buf_start = self.read_range(cut, self.now), cut
                self.last_tick_total, self.prev_hyp, self.backlog = int(cut * SR), [], True
                self.committed_end = max(self.committed_end, cut)
            else:
                self.pcm.flush()
                with self.pcm_path.open("rb") as f:
                    f.seek(int(cut * SR) * 2)
                    self.apple_pending = bytearray(f.read())
            self.apple_t0, self.apple_close_at, self.next_start = int(cut * SR) / SR, None, None
            self.apple_out_at, self.stable = self.now, {"text": "", "at": self.now, "sent": False}
            self.apple_safe = max(self.apple_safe, self.apple_t0)
            if self.want is w:  # 갈아타는 사이에 또 눌렀으면 지금 언어로 이어 받고, 새로 누른 것은 다음 틱에 본다
                self._set_mode(w)
            self.stats["switches"] = self.stats.get("switches", 0) + 1
            return True

    async def _switch_whisper(self, w: dict) -> bool:
        if self.backlog:  # 모인 소리를 앞 언어로 다 받아쓴 뒤에
            return False
        limit = self.last_tick_total / SR - 0.4  # 마지막으로 받아쓴 소리의 끝에 걸린 낱말은 새 언어에서 다시 듣는다
        await self._commit([{k: x[k] for k in ("start", "end", "word", "lang") if k in x} for x in self.prev_hyp if x["end"] <= limit])
        self.prev_hyp, self.tentative = [], ""
        if self.open_utt:
            await self._close_utterance()
        if self.committed_end > self.buf_start:
            n = min(len(self.audio), int((self.committed_end - self.buf_start) * SR))
            self.audio, self.buf_start = self.audio[n:], self.buf_start + n / SR
        await self._probe_end(count=False)  # 새 언어로 다시 들려 본다
        self.apple_want = self.apple_want and w["engine"] == "apple"
        if self.want is w:
            self._set_mode(w)
        self.stats["switches"] = self.stats.get("switches", 0) + 1
        return True

    # ---------- 확정/화자 ----------
    def _drop_overlap(self, words: list[dict]) -> list[dict]:
        # 버퍼에 이미 확정한 구간이 남아 있으면 같은 단어가 다시 나온다. 시각으로 1차 제거하고,
        # 타임스탬프 오차로 경계 단어가 겹치면 확정된 끝 n단어와 새 앞 n단어가 같은지로 한 번 더 제거한다.
        words = [w for w in words if w["end"] > self.committed_end + 0.05]
        if words and self.committed and abs(words[0]["start"] - self.committed_end) < 1.0:
            tail = [norm_word(w["word"]) for w in self.committed[-5:]]
            head = [norm_word(w["word"]) for w in words[:5]]
            for n in range(min(len(tail), len(head)), 0, -1):
                if tail[-n:] == head[:n]:
                    return words[n:]
        return words

    def _mark_dirty(self, idx: int) -> None:
        self.dirty_from = idx if self.dirty_from is None else min(self.dirty_from, idx)

    def _add_line(self, speaker: int, words: list[dict]) -> None:
        text = "".join(w["word"] for w in words).strip()
        start, end = words[0]["start"], words[-1]["end"]
        last = self.lines[-1] if self.lines else None
        if last and last["speaker"] == speaker and start - last["end"] < LINE_GAP:
            last["text"] = (last["text"] + " " + text).strip()
            last["end"] = round(end, 3)
            self._mark_dirty(len(self.lines) - 1)
        else:
            self.lines.append({"speaker": speaker, "start": round(start, 3), "end": round(end, 3), "text": text})
            self._mark_dirty(len(self.lines) - 1)
        self.last_speaker = speaker

    def _script_changes(self, w: dict) -> bool:
        """번역 녹음: 새 단어의 글자(한글/라틴)가 지금 발화의 마지막 글자 있는 단어와 다른가. 짧은 쉼에서 화자가 바뀌어
        한국어 발화와 영어 발화가 하나로 붙는 것을 막는다 (한국어 문장 속 "API" 같은 용어는 쉼이 없어 나뉘지 않는다)"""
        if set(self.langs) not in SCRIPT_PAIRS:
            return False
        new = script_lang(w["word"], self.langs)
        if new is None:
            return False
        last = next((x for x in (script_lang(v["word"], self.langs) for v in reversed(self.open_utt)) if x), None)
        return last is not None and last != new

    def _lang_parts(self, utt: list[dict]) -> list[list[dict]]:
        """Apple: 발화 안에서 워커가 고른 언어가 LANG_PART_SEC 넘게 이어지는 구간마다 나눈다. 짧게 바뀐 곳(언어 판정이
        흔들린 것)은 앞 구간에 붙인다. 두 언어 차례가 한 발화로 붙으면 혼합 방식의 Whisper 다시 받아쓰기가 한 언어로만
        받아써서 다른 언어 차례를 통째로 잃었고(영어 WER 4 → 24%), 언어가 바뀔 때마다 나누면 조각이 너무 잘아져(잘린 차례
        12/31) 영어 WER 16%였다"""
        runs: list[list[dict]] = []
        for w in utt:
            if runs and runs[-1][-1].get("lang") == w.get("lang"):
                runs[-1].append(w)
            else:
                runs.append([w])
        big = lambda r: r[-1]["end"] - r[0]["start"] >= LANG_PART_SEC and sum(bool(norm_word(x["word"])) for x in r) >= 2
        parts: list[list[dict]] = []
        for r in runs:
            if parts and (not big(r) or parts[-1][-1].get("lang") == r[0].get("lang")):
                parts[-1] += r
            elif parts and not big(parts[-1]):
                parts[-1] += r  # 앞이 짧은 조각뿐이면 뒤 구간과 합친다
                for x in parts[-1]:
                    x["lang"] = r[0].get("lang")
            else:
                parts.append(list(r))
        return parts

    async def _close_utterance(self) -> None:
        utt, self.open_utt, self.open_speaker = self.open_utt, [], None
        if not utt:
            return
        if self.engine == "apple" and self.langs:
            parts = self._lang_parts(utt)
            if len(parts) > 1:
                after = self.next_start
                for i, part in enumerate(parts):
                    self.open_utt = part
                    self.next_start = parts[i + 1][0]["start"] if i + 1 < len(parts) else after
                    await self._close_utterance_one()
                return
        self.open_utt = utt
        await self._close_utterance_one()

    async def _close_utterance_one(self) -> None:
        utt, self.open_utt, self.open_speaker = self.open_utt, [], None
        if not utt:
            return
        start, end = utt[0]["start"], utt[-1]["end"]
        emb = None
        if self.langs:
            # 번역 녹음: 임베딩을 기다리면 그동안 글도 초벌도 못 나간다. 우선 직전 화자로 두고 나중에 바로잡는다
            speaker = self.last_speaker or 1
        elif end - start >= MIN_EMBED_SEC or self.last_speaker is None:
            emb = await self._embed(self.read_range(start, end))
            speaker = self.speakers.assign(emb)
        else:
            speaker = self.last_speaker
        u = {"start": round(start, 3), "end": round(end, 3),
             "text": "".join(w["word"] for w in utt).strip(), "emb": emb, "speaker": speaker}
        if self.langs:  # 낱말 시각: 녹음이 끝난 뒤 transcript json의 words (목소리 맞추기·줄 기능이 쓴다)
            u["ws"] = [{"start": round(w["start"], 3), "end": round(w["end"], 3), "word": w["word"],
                        **({"lang": w["lang"]} if w.get("lang") else {})} for w in utt]
        if self.engine == "apple":
            # 혼합 방식의 다시 받아쓰기 범위: 앞뒤 REFINE_PAD를 넓히되 앞 발화 끝·다음 발화 시작을 넘지 않는다
            # (넘으면 이웃 발화의 단어가 두 번 나왔다: "Tuesday sound tight, do" + "Do we already ...")
            u["pad_lo"] = self.utts[-1]["end"] if self.utts else 0.0
            u["pad_hi"] = self.next_start
        self.next_start = None
        self.utts.append(u)
        if self.langs:
            self._queue_translation(u, utt)
            self.last_speaker = speaker
            self._rebuild_lines()
            if self.spk_task is None:
                self.spk_queue = asyncio.Queue()
                self.spk_task = asyncio.create_task(self._speaker_loop())
            self.spk_queue.put_nowait(u)
            return
        self._add_line(speaker, utt)
        await self._recluster()

    async def _speaker_loop(self) -> None:
        """번역 녹음: 끝난 발화에 화자를 붙인다. 화자 중심은 들어온 순서에 따라 달라지므로 하나씩, 발화 순서대로 한다.
        다시 묶기도 여기서만 해서 둘이 엇갈리지 않는다"""
        while (u := await self.spk_queue.get()) is not None:
            for v in await self._split_utterance(u):
                if v["end"] - v["start"] < MIN_EMBED_SEC and (self.speakers.centroids or self.people):
                    continue
                if self.spk_off or self.now - v["end"] > SPK_LATE_SEC:
                    # 밀렸다: 앞 발화의 화자로 두고 녹음이 끝난 뒤 정리에 맡긴다
                    self.stats["spk_late"] = self.stats.get("spk_late", 0) + 1
                    continue
                try:
                    v["emb"] = await self._embed(self.read_range(v["start"], v["end"]))
                except Exception as e:
                    print(f"[voice-notes] {self.id} 화자 판별 실패 (앞 발화의 화자로 둔다): {e}")
                    self.stats["errors"] += 1
                    continue
                self._set_speaker(self._pos(v), self._voice_speaker(v["emb"]) or self.speakers.assign(v["emb"]) + len(self.voice_names))
                v["spk_lag"] = round(self.now - v["end"], 2)
                self.stats.setdefault("spk_lags", []).append(v["spk_lag"])
            await self._recluster()

    def _voice_speaker(self, emb: np.ndarray) -> int | None:
        """등록한 목소리 가운데 뚜렷이 가장 닮은 사람의 번호 (없거나 애매하면 None: 지금 방식으로 붙인다)"""
        if self.voice_mat is None:
            return None
        sims = self.voice_mat @ voices.unit(emb)
        k = int(np.argmax(sims))
        second = float(np.max(np.delete(sims, k))) if len(sims) > 1 else -1.0
        if self.notes:
            # 회의 녹음: 누구와도 닮지 않았으면 등록 안 한 사람끼리 목소리로 나누고(None), 애매하면 가장 닮은 사람으로 둔다.
            # 녹음이 끝나면 등록한 목소리로 다시 맞추기(voices.apply)가 녹음 전체로 다시 정한다
            if float(sims[k]) < voices.UNKNOWN:
                return None
            self.names[k + 1] = self.voice_names[k]
            return k + 1
        if float(sims[k]) < voices.UNKNOWN or float(sims[k]) - second < voices.GAP:
            return None
        self.names[k + 1] = self.voice_names[k]
        return k + 1

    def speaker_names(self) -> dict[int, str]:
        """화면과 결과에 붙일 이름. 회의 녹음에서 등록하지 않은 사람은 "모르는 목소리"(여럿이면 1, 2…)"""
        if not (self.people and self.notes):
            return dict(self.names)
        base = len(self.voice_names)
        new = sorted({n for n in (*(u["speaker"] for u in self.utts if u["text"]), self.open_speaker or 0) if n > base})
        return self.names | {n: speakers.UNKNOWN + (f" {n - base}" if len(new) > 1 else "") for n in new}

    def _pos(self, u: dict) -> int:
        """발화의 지금 자리 (앞 발화를 나누면 뒤로 밀린다)"""
        return next(i for i in range(len(self.utts) - 1, -1, -1) if self.utts[i] is u)

    def _may_split(self, u: dict) -> bool:
        """나눠도 글과 번역의 짝이 안 어긋나는 발화인가. 정식 번역을 시작했으면 다시 번역해야 하고, Whisper로 다시 받아쓰는
        발화는 바뀐 글에 단어 시각이 없어 나눌 자리를 모른다"""
        return (u["end"] - u["start"] >= SPLIT_MIN_SEC and self.num_speakers != 1 and not self.closing
                and u["tr"] is None and "busy" not in u and "refine" not in u and u["text"] != FILL_TEXT)

    async def _split_utterance(self, u: dict) -> list[dict]:
        """긴 발화를 목소리가 바뀌는 단어 사이에서 나눈다. 나눈 조각들(안 나누면 그대로)을 돌려준다"""
        words, gate = u.pop("words", None), u.get("gate")
        try:
            if not words or not self._may_split(u):
                return [u]
            r = await self.http.post(f"{self.worker_url}/embed_windows", timeout=SPLIT_WAIT,
                                     files={"audio": ("utt.wav", wav_bytes(self.read_range(u["start"], u["end"])), "audio/wav")})
            r.raise_for_status()
            got = r.json()
            wins = [(a + u["start"], b + u["start"]) for a, b in got["windows"]]
            edge = [0, *(spk_split.find_cuts(words, wins, got["embeddings"]) if wins else []), len(words)]
            parts = [words[a:b] for a, b in zip(edge, edge[1:])]
            texts = ["".join(w["word"] for w in x).strip() for x in parts]
            if len(parts) < 2 or not all(map(norm_word, texts)):
                return [u]
            # 초벌도 조각마다 새로 받아, 글과 함께 한 번에 바꾼다
            drafts = await asyncio.gather(*(self._mt(t, u["lang"]) for t in texts)) if "draft_task" in u else [None] * len(parts)
            if not self._may_split(u):  # 그사이 정식 번역을 시작했거나 종료를 눌렀다
                return [u]
            if "draft_task" in u:
                u.pop("draft_task").cancel()
            u.pop("draft", None)
            out = [u, *({k: v for k, v in u.items() if k != "gate"} for _ in parts[1:])]
            for v, x, text, draft in zip(out, parts, texts, drafts):
                v.update(start=round(x[0]["start"], 3), end=round(x[-1]["end"], 3), text=text, **({"draft": draft} if draft else {}))
            at = self._pos(u) + 1
            self.utts[at:at] = out[1:]
            u["rest"] = out[1:]  # 번역 차례에는 u만 들어 있다: 이어서 번역한다
            self.stats["speaker_splits"] = self.stats.get("speaker_splits", 0) + len(out) - 1
            self._rebuild_lines()
            self.tr_dirty = True
            return out
        except Exception as e:
            print(f"[voice-notes] {self.id} 긴 발화의 목소리를 견주지 못함 (나누지 않는다): {type(e).__name__}: {e}")
            return [u]
        finally:
            if gate is not None:
                gate.set()

    def _set_speaker(self, i: int, speaker: int) -> None:
        if speaker == self.utts[i]["speaker"]:
            return
        for v in self.utts[i:]:  # 뒤 발화들은 아직 화자를 안 붙였으니 같이 따라간다
            v["speaker"] = speaker
        self.last_speaker = speaker
        self._rebuild_lines()
        self.tr_dirty = True

    async def _peek_speaker(self, utt: list[dict]) -> None:
        """번역 녹음: 길어지는 발화의 임시 화자 (받아쓰기를 기다리게 하지 않는다)"""
        if self.spk_off:
            return
        try:
            emb = await self._embed(self.read_range(utt[0]["start"], utt[-1]["end"]))
        except httpx.HTTPError:
            return
        speaker = self._voice_speaker(emb) or self.speakers.peek(emb) + len(self.voice_names)
        if self.open_utt is utt:  # 그사이 발화가 끝났으면 버린다
            self.open_speaker = speaker
            self.tr_dirty = True

    async def _finish_speakers(self) -> None:
        if self.peek_task is not None:
            self.peek_task.cancel()
        if self.spk_task is None:
            return
        self.spk_queue.put_nowait(None)
        try:
            async with asyncio.timeout(SPK_FINISH_WAIT):
                await self.spk_task
                await self._recluster(force=True)
        except TimeoutError:
            print(f"[voice-notes] {self.id} 남은 화자를 {SPK_FINISH_WAIT:.0f}초 안에 붙이지 못했어요")

    # ---------- 실시간 번역 ----------
    def _queue_translation(self, u: dict, words: list[dict]) -> None:
        """발화의 언어를 정하고(글자 수가 많은 쪽) 번역 차례에 넣는다. 한국어 발화는 받아쓰기만 한다 (번역 없음)"""
        by_script = script_lang(u["text"], self.langs) if set(self.langs) in SCRIPT_PAIRS else None
        count: dict[str, int] = {}
        for w in words:
            count[w.get("lang", self.lang_cur)] = count.get(w.get("lang", self.lang_cur), 0) + len(norm_word(w["word"]))
        u["lang"] = by_script or (max(count, key=count.get) if count else self.lang_cur)
        u["tr"] = None
        confs = [(w["conf"], len(norm_word(w["word"]))) for w in words if "conf" in w]
        n = sum(k for _, k in confs)
        if n:
            u["conf"] = round(sum(c * k for c, k in confs) / n, 3)
        if self._sent_already(u):
            # 중간 결과로 먼저 보낸 글을 Apple이 다시 확정해 준 것: 글자로 견주어 두 번 번역하지 않는다
            u["dup_text"], u["text"], u["tr"] = u["text"], "", ""
            self.tr_stats["dropped"] = self.tr_stats.get("dropped", 0) + 1
            return
        if u["lang"] == "ko" or self.translator is None or not norm_word(u["text"]):
            u["tr"] = ""
            if u["lang"] == "ko" and self.translator is not None and norm_word(u["text"]):
                self.translator.remember(u["text"], u["text"])  # 문맥으로만 쓴다
            self.draft = {"src": "", "tr": ""}
            return
        if self.closing:
            return
        self.draft = {"src": "", "tr": ""}
        if self.tr_queue is None:
            self.tr_queue = asyncio.Queue()
            self.tr_task = asyncio.create_task(self._translate_loop())
        self.tr_queue.put_nowait(u)

    def _sent_already(self, u: dict) -> bool:
        a = norm_word(u["text"])
        if len(a) < 2:
            return False
        for v in self.utts[-4:-1]:
            b = norm_word(v.get("text") or v.get("dup_text") or "")
            if b and u["start"] - v["end"] < 1.0 and (a == b or b.endswith(a)):
                return True
        return False

    async def _translate_loop(self) -> None:
        # 한 번에 하나씩, 확정된 순서대로 번역한다. 받아쓰기(틱)와는 따로 돌아서 번역이 늦어도 받아쓰기는 밀리지 않는다.
        while True:
            u = await self.tr_queue.get()
            if self.warm_task is not None:  # 모델 예열이 끝난 뒤에 (모델에 요청이 둘 겹치지 않게)
                await asyncio.gather(self.warm_task, return_exceptions=True)
            if self._drop_noise(self._pos(u)):
                self._rebuild_lines()
                self.tr_dirty = True
                continue
            await self._do_translate(self._pos(u))

    def set_light(self, on) -> bool:
        """예전 "가볍게" 단추. 이제 번역 녹음은 늘 가볍게 돈다 (Whisper 다시 받아쓰기·말하는 중 초벌 없음)"""
        return False

    async def _do_translate(self, i: int) -> None:
        u = self.utts[i]
        u["busy"] = True
        found = self.matcher.correct(u["text"]) if self.matcher is not None else {}
        u["terms"] = [t["term"] for t in found.get("terms") or []]
        u["nuance"] = found.get("nuance") or []
        if u["nuance"] or found.get("amounts"):
            self._rebuild_lines()
            self.tr_dirty = True

        def on_text(part: str) -> None:
            # 흘려 받는 대로 번역 자리에 보여 준다 (다 오면 확정)
            if u.get("tr") is None and part:
                u["draft"], u["draft_part"] = part, True
                self._rebuild_lines()
                self.tr_dirty = True
        try:
            text, info = await self.translator.translate(u["text"], u["lang"], found, on_text=on_text)
            self.tr_stats["count"] += 1
            self.tr_stats["secs"].append(info["sec"])
            if info.get("first") is not None:
                self.tr_stats.setdefault("firsts", []).append(info["first"])
            if info.get("truncated"):
                u["truncated"] = True
                self.tr_stats["truncated"] = self.tr_stats.get("truncated", 0) + 1
        except Exception as e:
            # 번역 모델이 꺼졌거나 실패했다: 이 발화만 Apple 번역으로 (그것도 안 되면 빈 번역)
            print(f"[voice-notes] {self.id} 번역 실패, Apple 번역으로: {e}")
            self.tr_stats["errors"] += 1
            text = (await self._mt(u["text"], u["lang"])) or ""
            u["tr_error"] = True
            if text:
                u["tr_from_draft"] = True
                self.tr_stats["fallbacks"] = self.tr_stats.get("fallbacks", 0) + 1
        u["tr"], u["tr_lang"] = text, "ko"
        u.pop("draft_part", None)
        # 말이 끝난 뒤(오디오 시각) 번역이 붙기까지 걸린 시간
        lag = round(self.now - u["end"], 2)
        self.tr_stats["lags"].append(lag)
        u["tr_lag"] = lag
        self._rebuild_lines()
        self.tr_dirty = True

    def _drop_noise(self, i: int) -> bool:
        """말이 아닌 것으로 보이는 발화는 지우고 번역하지 않는다"""
        u = self.utts[i]
        # 못 받아쓴 빈 구간이나 늘어진 저신뢰 단어로 뗀 발화: Whisper도 받아쓰지 못했다
        lost = "apple_text" not in u and (u["text"] == FILL_TEXT or u.get("conf", 1.0) < FRAG_MIN_CONF
                                          and self._stretched({"word": u["text"], "start": u["start"], "end": u["end"], "conf": u["conf"]}))
        # 다시 받아쓰지 않은 짧은 조각이 앞 발화의 다시 받아쓴 글 끝과 같다 (Apple 단어 시각이 늦어 앞 발화의
        # Whisper 범위에 이미 들어갔다: "causing it?" + "it?"), 또는 신뢰도가 낮다
        if not (lost or self._dup_of_prev(i) or self._weak_fragment(u)):
            return False
        u["dup_text"], u["text"], u["tr"] = u["text"], "", ""
        self.tr_stats["dropped"] = self.tr_stats.get("dropped", 0) + 1
        return True

    def _weak_fragment(self, u: dict) -> bool:
        return self.engine == "apple" and "apple_text" not in u and u["end"] - u["start"] < REFINE_MIN_SEC \
            and u.get("conf", 1.0) < FRAG_MIN_CONF

    def _dup_of_prev(self, i: int) -> bool:
        u = self.utts[i]
        if i == 0 or self.engine != "apple" or "apple_text" in u or u["end"] - u["start"] >= REFINE_MIN_SEC:
            return False
        prev = self.utts[i - 1]
        a, b = norm_word(u["text"]), norm_word(prev["text"])
        return bool(a) and "apple_text" in prev and u["start"] - prev["end"] < 0.5 and b.endswith(a)

    # ---------- 초벌 번역 (워커 /mt: Apple 번역, 안 되면 NLLB) ----------
    async def _warm_mt(self) -> None:
        """이 녹음에서 쓸 언어쌍의 초벌 번역을 미리 준비시킨다 (첫 문장이 1초쯤 더 걸린다)"""
        try:
            await self.http.post(f"{self.worker_url}/mt/warm", timeout=30,
                                 data={"pairs": ",".join(f"{x}>ko" for x in self.langs if x != "ko")})
        except (httpx.HTTPError, RuntimeError):  # RuntimeError: 그 사이 녹음이 끝나 연결을 닫았다
            pass

    async def _mt(self, text: str, src: str) -> str | None:
        try:
            r = await self.http.post(f"{self.worker_url}/mt", data={"text": text, "src": src,
                                                                  "dst": "ko"}, timeout=10)
        except httpx.HTTPError:
            return None
        if r.status_code == 503:
            self.draft_off = True  # 모델이 없다: 이번 녹음은 초벌 번역 없이
            return None
        return r.json()["text"] if r.status_code == 200 else None

    def _live_lang(self) -> str:
        """말하는 중인 글의 언어: Apple은 워커가 임시 글을 고른 언어, 확정 조각만 있으면 그 조각들의 언어"""
        if self.engine != "apple":
            return self.lang_cur
        if self.tentative and self.tentative_lang in self.langs:
            return self.tentative_lang
        count: dict[str, int] = {}
        for w in self.open_utt:
            count[w.get("lang", self.lang_cur)] = count.get(w.get("lang", self.lang_cur), 0) + len(norm_word(w["word"]))
        return max(count, key=count.get) if count else self.lang_cur

    def _draft_utterance(self, u: dict) -> None:
        """확정된 발화를 바로 초벌 번역한다 (gemma4 확정 번역이 오기 전까지 보여 줄 것)"""
        async def run():
            out = await self._mt(u["text"], u["lang"])
            if out and u.get("tr") is None:
                u["draft"] = out
                u.pop("draft_part", None)
                self.tr_stats["utt_drafts"] = self.tr_stats.get("utt_drafts", 0) + 1
                u["draft_lag"] = round(self.now - u["end"], 2)
                self._rebuild_lines()
                self.tr_dirty = True
        u["draft_task"] = asyncio.create_task(run())

    def take_tr_dirty(self) -> bool:
        d, self.tr_dirty = self.tr_dirty, False
        return d

    async def _drop_waiting(self) -> None:
        """종료를 눌렀다: 기다리거나 돌고 있는 gemma 번역과 Whisper 다시 받아쓰기를 끊는다 (연결을 끊으면 워커가 Ollama도 끊는다)"""
        self.closing = True
        jobs = dict(self.refine_jobs)
        tasks = {t for t in (self.tr_task, self.warm_task, *jobs.values(), *(u.pop("stt_task", None) for u in self.utts)) if t is not None}
        for t in tasks:
            t.cancel()

        async def stop(job: str) -> None:
            try:
                await self.http.post(f"{self.worker_url}/stop/{job}", headers={"X-Voice-Notes": "1"}, timeout=2)
            except httpx.HTTPError:
                pass
        await asyncio.gather(*map(stop, jobs))
        if tasks:
            await asyncio.wait(tasks, timeout=2)

    async def _finish_drafts(self) -> None:
        """정식 번역을 못 한 발화는 초벌로 남긴다. 초벌도 없으면 Apple 번역을 짧게 한 번 해 본다"""
        waits = set()
        for i, u in enumerate(self.utts):
            if u.get("tr") is not None or self._drop_noise(i):
                continue
            if ("draft" not in u or u.get("draft_part")) and not self.draft_off and (u.get("draft_task") is None or u["draft_task"].done()):
                self._draft_utterance(u)
            if u.get("draft_task") is not None:
                waits.add(u["draft_task"])
        if waits:
            for t in (await asyncio.wait(waits, timeout=FINISH_DRAFT_SEC))[1]:
                t.cancel()
        if self.translator is not None:
            await self.translator.aclose()
        self._fill_untranslated()

    def _fill_untranslated(self) -> None:
        for u in self.utts:  # 끝내 번역하지 못한 발화: 초벌이라도 있으면 그것을 (비워 두는 것보다 낫다)
            if u.get("tr") is None:
                u["tr"], u["tr_error"] = u.get("draft") or "", True
                if u["tr"]:
                    u["tr_from_draft"] = True
                    self.tr_stats["draft_left"] = self.tr_stats.get("draft_left", 0) + 1
        self._rebuild_lines()

    def translation_summary(self) -> dict:
        s = self.tr_stats
        med = lambda xs: round(float(np.median(xs)), 2) if xs else None
        p90 = lambda xs: round(float(np.percentile(xs, 90)), 2) if xs else None
        return {"count": s["count"], "errors": s["errors"], "lang_detects": s["lang_detects"],
                "drafts": s.get("drafts", 0), "utt_drafts": s.get("utt_drafts", 0), "dropped": s.get("dropped", 0),
                "eos_commits": self.stats.get("eos_commits", 0),
                "lang_switches": s.get("lang_switches", 0), "fast_closes": self.stats.get("fast_closes", 0),
                "engine": self.engine, "engine_note": self.engine_note, "fixes": s.get("fixes", 0),
                "refine": self.engine == "apple" and self.refine, "refines": self.stats.get("refines", 0),
                "refine_sec_avg": round(self.stats.get("refine_sec", 0.0) / max(1, self.stats.get("refines", 0)), 2),
                "lag_median": med(s["lags"]), "lag_p90": p90(s["lags"]),
                "stable_commits": self.stats.get("stable_commits", 0), "spk_late": self.stats.get("spk_late", 0),
                "spk_lag_median": med(self.stats.get("spk_lags", [])), "truncated": s.get("truncated", 0),
                "fallbacks": s.get("fallbacks", 0), "first_token_median": med(s.get("firsts", [])),
                "draft_left": s.get("draft_left", 0),
                "sec_median": med(s["secs"]), "wait_median": med(s["waits"]),
                "gpu_sec": round(sum(s["runs"]), 2),  # Ollama가 GPU를 쓴 시간 합
                "backend": getattr(self.translator, "name", None), "model": getattr(self.translator, "model", None)}

    async def _recluster(self, force: bool = False) -> None:
        base = len(self.voice_names)  # 등록한 목소리로 붙인 번호(1..base)는 그대로 두고 나머지 사람만 다시 묶는다
        idx = [i for i, u in enumerate(self.utts) if u["emb"] is not None and u["speaker"] > base]
        if len(idx) < 2 or len(idx) == self.reclustered_n:
            return
        if not force and self.now - self.last_recluster < RECLUSTER_SEC:
            return
        self.last_recluster, self.reclustered_n = self.now, len(idx)
        t0 = time.perf_counter()
        try:
            r = await self.http.post(f"{self.worker_url}/cluster", json={
                "embeddings": [[round(float(x), 5) for x in self.utts[i]["emb"]] for i in idx],
                "num_speakers": 0 if base else self.num_speakers, "threshold": SPK_THRESHOLD})
            r.raise_for_status()
        except httpx.HTTPError as e:
            # 다시 묶기는 보정일 뿐이라 실패해도 실시간 표시는 계속한다 (녹음 후 정밀 처리가 바로잡음)
            print(f"[voice-notes] {self.id} 화자 다시 묶기 실패: {e}")
            return
        labels = dict(zip(idx, r.json()["labels"]))
        self.stats["reclusters"] += 1
        took = time.perf_counter() - t0  # 발화가 쌓일수록 늘어나는지 1시간 시험에서 본다
        self.stats["recluster_sec"] += took
        self.stats["recluster_max_sec"] = max(self.stats["recluster_max_sec"], took)

        # 처음 말한 순서대로 1, 2, 3… 번호를 붙인다. 앞쪽 화자 번호가 녹음 중에 자꾸 바뀌지 않게 한다.
        order: dict[int, int] = {}
        for i in idx:
            order.setdefault(labels[i], base + len(order) + 1)
        prev = self.utts[0]["speaker"] if base else 1
        for i, u in enumerate(self.utts):
            # 임베딩이 없는 짧은 발화는 바로 앞 발화의 화자를 따른다 (처음 정할 때와 같은 규칙)
            new = order[labels[i]] if i in labels else prev if u["emb"] is None else u["speaker"]
            if new != u["speaker"]:
                self.stats["relabels"] += 1
            u["speaker"] = prev = new
        groups = [[self.utts[i]["emb"] for i in idx if order[labels[i]] == k] for k in sorted(order.values())]
        self.speakers.reset([np.mean(g, axis=0) for g in groups], [len(g) for g in groups])
        self.last_speaker = self.utts[-1]["speaker"]
        self._rebuild_lines()
        self.tr_dirty = bool(self.langs) or self.tr_dirty

    def _rebuild_lines(self) -> None:
        lines: list[dict] = []
        for u in self.utts:
            if not u["text"]:
                continue  # 혼합 방식에서 지운 중복 조각
            last = lines[-1] if lines else None
            # 번역 녹음은 언어가 바뀌거나(줄마다 번역 방향이 하나) 줄이 길어지면 같은 화자라도 나눈다
            if (last and last["speaker"] == u["speaker"] and u["start"] - last["end"] < LINE_GAP
                    and (not self.langs or last["lang"] == u["lang"] and u["end"] - last["start"] <= TR_LINE_SEC)):
                last["text"] = (last["text"] + " " + u["text"]).strip()
                last["end"] = u["end"]
            else:
                last = {"speaker": u["speaker"], "start": u["start"], "end": u["end"], "text": u["text"]}
                lines.append(last)
                if self.langs:
                    last.update(lang=u["lang"], tr="", tr_pending=False, tr_parts=[])
            if self.langs:
                wait = u["tr"] is None
                last["tr"] = " ".join(x for x in (last["tr"], u["tr"]) if x)
                last["tr_pending"] = last["tr_pending"] or wait
                if u.get("fix"):
                    last["fix"] = last.get("fix", []) + u["fix"]
                if u.get("nuance"):  # 숨은 뜻 (⚠)
                    last["nuance"] = [*last.get("nuance", []), *(n for n in u["nuance"] if n["id"] not in {x["id"] for x in last.get("nuance", [])})]
                # 화면용: 발화 순서대로 [번역, 확정 전인가]. 확정이 없으면 초벌, 초벌도 없으면 빈 글
                if wait or u["tr"]:
                    last["tr_parts"].append([(u.get("draft") or "") if wait else u["tr"], wait])
        for ln in lines:
            if self.langs and not ln["tr_pending"]:
                del ln["tr_parts"]  # 모두 확정됐으면 tr과 같다
        k = next((i for i, (a, b) in enumerate(zip(self.lines, lines)) if a != b), min(len(self.lines), len(lines)))
        if k < max(len(self.lines), len(lines)):
            self._mark_dirty(k)
        self.lines = lines

    def _stretched(self, w: dict) -> bool:
        """한·일 Apple 번역 녹음: 다른 언어 말을 덮은 듯한 늘어진 저신뢰 단어인가 (STRETCH_SEC)"""
        dur = w["end"] - w["start"]
        return (self.engine == "apple" and self.refine and not self.light and bool(self.langs) and "ja" in self.langs and dur >= STRETCH_SEC
                and (w.get("conf", 1.0) < STRETCH_CONF or len(norm_word(w.get("word", ""))) / dur < STRETCH_RATE))

    async def _fill_gap(self, start: float) -> None:
        """한·일 Apple: 지난 확정 단어 끝에서 start까지 두 엔진이 모두 아무것도 안 냈는데 말소리가 있으면 그 구간을 따로 한
        발화로 닫는다 (Whisper가 다시 받아쓴다, FILL_GAP)"""
        if self.light:
            return  # 가볍게: Whisper를 안 쓰니 채울 수 없다
        a = self.committed_end
        if not (self.engine == "apple" and self.refine and self.langs and "ja" in self.langs) \
                or a <= 0 or start - a < FILL_GAP:
            return
        spans = await self._speech_spans(self.read_range(a + 0.1, start - 0.1))
        if not spans or sum(e - b for b, e in spans) < FILL_MIN_SPEECH:
            return
        lo, hi = a + 0.1 + spans[0][0], a + 0.1 + spans[-1][1]
        if self.open_utt:
            self.next_start = lo
            await self._close_utterance()
        self.open_utt = [{"word": FILL_TEXT, "start": round(lo, 3), "end": round(hi, 3), "lang": self.lang_cur}]
        self.stats["gap_fills"] = self.stats.get("gap_fills", 0) + 1
        self.next_start = start
        await self._close_utterance()

    async def _commit(self, words: list[dict]) -> None:
        for w in words:
            # 단어마다 본다: 앞뒤 한국어가 같은 확정 묶음으로 오면 그 사이 빈 구간을 묶음 첫 단어로는 못 찾았다
            await self._fill_gap(w["start"])  # 혼합 방식일 때만 (번역 녹음은 하지 않는다)
            gap = w["start"] - self.open_utt[-1]["end"] if self.open_utt else 0.0
            stretched = self._stretched(w)
            if self.open_utt and (stretched or gap > CHUNK_GAP
                                  or (self.langs and gap > SCRIPT_SPLIT_GAP and self._script_changes(w))):
                self.next_start = w["start"]  # 혼합 방식의 다시 받아쓰기가 다음 발화 첫 단어까지 넓혀 읽지 않게
                await self._close_utterance()
            self.open_utt.append(w)
            self.committed.append(w)
            self.committed_end = w["end"]
            if stretched:
                # 이 단어만 한 발화로 닫는다: Whisper가 그 구간을 언어부터 다시 받아쓴다 (REFINE_MIN_SEC보다 길다)
                self.stats["stretch_splits"] = self.stats.get("stretch_splits", 0) + 1
                await self._close_utterance()
        self.committed = self.committed[-50:]
        # 길어지는 발화는 끝나기 전에 임시 화자를 먼저 보여준다 (군집 중심은 건드리지 않음)
        if self.open_utt and self.open_speaker is None:
            s, e = self.open_utt[0]["start"], self.open_utt[-1]["end"]
            if e - s < PEEK_SEC:
                pass
            elif self.langs:
                if self.peek_task is None or self.peek_task.done():
                    self.peek_task = asyncio.create_task(self._peek_speaker(self.open_utt))
            else:
                self.open_speaker = self.speakers.peek(await self._embed(self.read_range(s, e)))

    # ---------- utterance 방식 ----------
    def _vad(self) -> None:
        """새로 들어온 100ms 프레임마다 말소리인지 보고 seg_start/last_voice를 갱신한다."""
        while self.total - self.vad_pos >= VAD_FRAME:
            off = self.vad_pos - int(round(self.buf_start * SR))
            frame = self.audio[off:off + VAD_FRAME] if off >= 0 else np.zeros(0, dtype=np.float32)
            self.vad_pos += VAD_FRAME
            if len(frame) < VAD_FRAME:
                continue
            rms = float(np.sqrt(np.mean(frame ** 2)))
            self.vad_rms = (self.vad_rms + [rms])[-300:]  # 마지막 값이 vad_pos 바로 앞 100ms
            floor = float(np.percentile(self.vad_rms, 10)) if len(self.vad_rms) >= 10 else SILENCE_RMS
            if rms > max(SILENCE_RMS, floor * VAD_RATIO):
                t = self.vad_pos / SR
                if self.seg_start is None:
                    # 말 첫소리와 사이에 낀 작은 소리를 놓치지 않게, 직전 구간이 2초 안에 끝났으면 거기서부터 잇고
                    # 아니면 0.4초 앞부터 잡는다
                    s0 = t - VAD_FRAME / SR
                    self.seg_start = self.last_cut if s0 - self.last_cut < 2.0 else s0 - 0.4
                self.last_voice = t

    async def _transcribe_segment(self, start: float, end: float) -> bool:
        """[start, end] 구간을 한 번 받아써서 모두 확정한다."""
        a = max(0.0, start)
        res = await self._transcribe(self.read_range(a, end + 0.15))
        lang = {"lang": res["language"]} if self.langs else {}
        self.stats["ticks"] += 1
        self.stats["stt_sec"] += res.get("elapsed", 0)
        words = []
        for seg in res["segments"]:
            if seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -1.0:
                continue
            for w in seg["words"]:
                if norm_word(w["word"]):
                    words.append({"start": w["start"] + a, "end": w["end"] + a, "word": w["word"], **lang})
        await self._commit(words)
        return bool(words)

    async def _partial(self) -> bool:
        """hybrid: 새 오디오를 Zipformer에 이어 넣고 임시 글자를 갱신한다. 바뀌었으면 True."""
        start = max(self.zip_pos, int(round(self.buf_start * SR)))
        if self.total - start < int(0.2 * SR) and not self.zip_reset:
            return False
        off = start - int(round(self.buf_start * SR))
        try:
            r = await self.http.post(
                f"{self.worker_url}/partial",
                files={"audio": ("p.wav", wav_bytes(self.audio[off:]), "audio/wav")},
                data={"sid": self.id, "reset": str(self.zip_reset).lower()})
            r.raise_for_status()
        except httpx.HTTPError as e:
            print(f"[voice-notes] {self.id} 임시 글자 실패: {e}")
            return False
        self.zip_pos, self.zip_reset = self.total, False
        text = glossary_fix.fix(r.json()["text"], self.fix_cands)[0] if self.fix_cands else r.json()["text"]
        if text == self.tentative:
            return False
        self.tentative = text
        return True

    async def _tick_utterance(self, force: bool) -> bool:
        self._vad()
        partial = self.mode == "hybrid" and not force and (self.seg_start is not None or self.zip_reset) \
            and await self._partial()
        # 받아쓰기는 디스크 PCM에서 읽으므로 메모리 버퍼는 VAD에 필요한 만큼만 남긴다
        keep = len(self.audio) - 2 * SR
        if keep > 0:
            self.audio = self.audio[keep:]
            self.buf_start += keep / SR
        changed, quiet_end = False, 0.0
        if self.seg_start is not None:
            gap = self.now - self.last_voice
            length = self.last_voice - self.seg_start
            cut = (force or (gap >= SEG_END_GAP and length >= SEG_MIN_SEC) or gap >= 1.5
                   or (length >= SEG_MAX_SEC and gap >= SEG_CUT_GAP) or self.now - self.seg_start >= SEG_HARD_SEC)
            if not cut and length >= SEG_MAX_SEC + 1.0:
                # 쉼 없이 길게 이어지면 최근 1.5초 안에서 가장 조용한 100ms에서 자른다
                recent = self.vad_rms[-15:]
                q = len(recent) - int(np.argmin(recent))  # 끝에서 몇 프레임 앞인지
                cut, quiet_end = True, self.vad_pos / SR - (q - 0.5) * VAD_FRAME / SR
            if cut:
                end = self.last_voice if gap >= SEG_CUT_GAP else self.now
                if quiet_end > self.seg_start:
                    end = quiet_end
                seg_start, self.seg_start = self.seg_start, None
                self.last_cut = end + 0.15  # _transcribe_segment가 끝을 0.15초 넓혀 읽는다
                changed = await self._transcribe_segment(seg_start, end)
                if self.mode == "hybrid":
                    # 확정된 구간의 임시 글자는 지우고, 다음 말부터 새로 받는다
                    self.tentative, self.zip_reset, self.zip_pos = "", True, int(end * SR)
                    changed = True
                if gap >= SEG_END_GAP and self.open_utt:
                    await self._close_utterance()  # 발화가 끝났으면 바로 화자를 정한다
                    changed = True
        elif self.open_utt and self.now - self.open_utt[-1]["end"] > SEG_END_GAP + 0.3:
            await self._close_utterance()
            changed = True
        return changed or partial

    # ---------- 한 번의 갱신 ----------
    async def tick(self, force: bool = False) -> bool:
        """새 오디오를 반영한다. 화면에 보낼 변화가 있으면 True."""
        if self.want is not None and self.ready and not force and await self._switch():
            return True
        if not self.ready:
            return False
        return await self._tick(force)

    async def _tick(self, force: bool = False) -> bool:
        if self.record_only:
            return False
        if self.engine == "apple":
            async with self.lock:
                changed = await self._tick_apple(force)
            if self.engine == "apple":
                return changed
            # 방금 whisper로 바꿨다: 아래 whisper 방식으로 이어서 받아쓴다
        elif self.apple_want and not force:
            async with self.lock:
                if await self._probe():
                    return True
        if self.mode in ("utterance", "hybrid"):
            async with self.lock:
                return await self._tick_utterance(force)
        while self.backlog:
            async with self.lock:
                changed = await self._catch_up()
            if changed and not force:
                return True
        async with self.lock:
            new = self.total - self.last_tick_total
            # 발화가 끝났는지(쉼이 이어지는지)는 전사 없이도 판단할 수 있다
            if (not force and self.open_utt and not self.prev_hyp
                    and self.now - self.open_utt[-1]["end"] > CHUNK_GAP + self.tick_sec):
                await self._close_utterance()
                return True
            if not force and new < self.tick_sec * SR and not (self.langs and await self._speech_ended(new)):
                return False
            self.last_tick_total = self.total
            buf, start = self.audio.copy(), self.buf_start
            if len(buf) < int(0.3 * SR):
                return False

            if not force and not self.prev_hyp and new and float(np.sqrt(np.mean(buf[-new:] ** 2))) < self._silence_rms():
                # 조용한 구간: 전사하지 않고 버퍼만 1초로 줄인다
                self.activity = "silence"
                drop = len(self.audio) - SR
                if drop > 0 and not self.open_utt:
                    self.audio = self.audio[drop:]
                    self.buf_start += drop / SR
                if self.open_utt:
                    await self._close_utterance()
                    return True
                return False

            if not force and VAD_SKIP:
                spans = await self._speech_spans(buf)
                if spans is not None:
                    total = sum(e - s for s, e in spans)
                    since = len(buf) / SR - new / SR - 0.3  # 새로 들어온 소리 (앞 0.3초 포함)
                    recent = sum(max(0.0, e - max(s, since)) for s, e in spans)
                    if self.langs and self.prev_hyp and total >= VAD_MIN_SPEECH and recent < VAD_MIN_SPEECH:
                        # 번역 녹음: 새 소리에 말이 없다 = 말이 끝났다. 두 번 같게 나오기를 한 틱 더 기다리지 않고 지난
                        # 받아쓰기를 그대로 확정하고 발화를 닫아 바로 번역으로 넘긴다 (말 끝 → 번역 표시가 2초쯤 줄어든다)
                        self.stats["vad_skips"] += 1
                        self.stats["fast_closes"] = self.stats.get("fast_closes", 0) + 1
                        self.activity = "silence"
                        await self._commit([{k: w[k] for k in ("start", "end", "word", "lang") if k in w} for w in self.prev_hyp])
                        self.prev_hyp, self.tentative = [], ""
                        if self.open_utt:
                            await self._close_utterance()
                        if self.committed_end > self.buf_start:
                            cut = int((self.committed_end - self.buf_start) * SR)
                            self.audio = self.audio[cut:]
                            self.buf_start += cut / SR
                        return True
                    if total < VAD_MIN_SPEECH or (recent < VAD_MIN_SPEECH and not self.prev_hyp):
                        # 말이 없다: 받아쓰지 않는다. 버퍼 전체에 말이 없으면 임시 글자도 지어낸 것이라 버린다
                        self.stats["vad_skips"] += 1
                        self.activity = "silence"
                        changed = False
                        if total < VAD_MIN_SPEECH:
                            changed = bool(self.prev_hyp)
                            self.prev_hyp, self.tentative = [], ""
                            drop = len(self.audio) - SR
                            if drop > 0 and not self.open_utt:
                                self.audio = self.audio[drop:]
                                self.buf_start += drop / SR
                        elif len(self.audio) / SR > MAX_BUF_SEC:
                            drop = len(self.audio) - SR
                            self.audio = self.audio[drop:]
                            self.buf_start += drop / SR
                        if self.open_utt and total < VAD_MIN_SPEECH:
                            await self._close_utterance()
                            changed = True
                        return changed

            if self.langs and not force and VAD_SKIP and spans:
                await self._pause_commit(start, start + (len(buf) - new) / SR, spans)
                await self._lang_check(buf, start, spans)
                buf, start = self.audio.copy(), self.buf_start  # 언어가 바뀌었으면 새 구간부터
                if len(buf) < int(0.3 * SR):
                    return True
            self.activity = "transcribing"
            res = await self._transcribe(buf, lang_from=max(0.0, self.committed_end - start))
            lang = {"lang": res["language"]} if self.langs else {}
            self.stats["ticks"] += 1
            self.stats["stt_sec"] += res.get("elapsed", 0)
            words = self._words(res, start, lang)

            eos = None
            if (self.langs and not force and VAD_SKIP and spans and len(buf) / SR - spans[-1][1] >= EOS_GAP
                    and start + spans[-1][1] > self.committed_end):
                # 번역 녹음: 버퍼 끝이 조용하다 = 말이 끝났다. 버퍼 중간의 쉼까지 말 끝으로 보면 한 차례 안의 문장 사이 쉼에서
                # 잘려(잘린 차례 2 → 10/31) 한 번만 받아쓴 결과를 확정하게 되어 CER이 6 → 27%로 나빠졌다
                eos = start + spans[-1][1]
            if force:
                n = len(words)
            elif eos is not None:
                # 말이 끝난 뒤 받아쓴 결과라 두 번 같게 나오기를 기다리지 않고, 끝난 지점 앞 단어를 모두 확정한다
                n = sum(1 for w in words if w["end"] <= eos + 0.3)
                self.stats["eos_commits"] = self.stats.get("eos_commits", 0) + 1
            else:
                n = 0
                while (n < min(len(words), len(self.prev_hyp))
                       and norm_word(words[n]["word"]) == norm_word(self.prev_hyp[n]["word"])):
                    n += 1
                if n == 0 and len(buf) / SR > MAX_BUF_SEC:
                    limit = start + len(buf) / SR - FORCE_KEEP_SEC
                    n = sum(1 for w in words if w["end"] < limit)
            for w in words[:n]:
                if w.get("seg_end") and len(w["seg_norm"]) >= REPEAT_MIN_CHARS:
                    self.sent_log.append((w["end"], w["seg_norm"], w["seg_text"]))
            self.sent_log = [x for x in self.sent_log if x[0] > self.now - REPEAT_WINDOW]
            await self._commit([{k: w[k] for k in ("start", "end", "word", "lang") if k in w} for w in words[:n]])
            self.prev_hyp = words[n:]
            self.tentative = "".join(w["word"] for w in self.prev_hyp).strip()
            if eos is not None and n and self.open_utt:
                await self._close_utterance()  # 말 끝까지 확정했으니 발화를 바로 닫아 번역으로 넘긴다

            # 전사 버퍼 정리: 확정된 앞부분은 버린다
            if len(self.audio) / SR > TRIM_SEC and self.committed_end > self.buf_start:
                cut = int((self.committed_end - self.buf_start) * SR)
                self.audio = self.audio[cut:]
                self.buf_start += cut / SR
            elif not words and len(self.audio) / SR > TRIM_SEC:
                drop = len(self.audio) - SR
                self.audio = self.audio[drop:]
                self.buf_start += drop / SR
            return True

    def _words(self, res: dict, start: float, lang: dict) -> list[dict]:
        """받아쓴 결과에서 쓸 단어만, 녹음 시작부터의 시각으로"""
        words, repeated = [], {n for n in self._repeated(norm=True)}
        for seg in res["segments"]:
            # Whisper 기준과 같은 무음 판정: 말소리 없을 확률이 높고 확신도 낮으면 환각으로 본다
            if seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -1.0:
                continue
            sn = norm_word(seg["text"])
            if sn in repeated:  # 최근 REPEAT_WINDOW 안에 이미 REPEAT_MAX번 확정된 문장
                self.stats["repeat_drops"] += 1
                continue
            seg_words = [w for w in seg["words"] if norm_word(w["word"])]
            for i, w in enumerate(seg_words):
                words.append({"start": w["start"] + start, "end": w["end"] + start, "word": w["word"], **lang,
                              "seg_end": i == len(seg_words) - 1, "seg_norm": sn, "seg_text": seg["text"].strip()})
        return self._drop_overlap(words)

    async def _catch_up(self) -> bool:
        """워커가 켜지는 동안 모인 소리를 앞에서부터 한 조각 받아써 확정한다 (Whisper rolling).
        번역 녹음은 쉼마다 끊어 언어를 새로 감지한다: 평소 방식(_lang_check)은 언어가 바뀌면 그 앞의 소리를 버린다.
        짧게 남았거나 아직 말이 이어지는 중이면 나머지는 평소 방식에 맡긴다"""
        have = len(self.audio) / SR
        if have <= (2.0 if self.langs else CATCH_SEC):
            self.backlog = False
            return False
        start, buf = self.buf_start, self.audio[:int(CATCH_SEC * SR)].copy()
        size = len(buf) / SR
        spans = await self._speech_spans(buf)
        cut = size - 1.0  # 쉼이 없으면 여기서 끊는다
        if spans:
            stops = [b for (_, b), (a, _) in zip(spans, spans[1:]) if a - b >= LANG_GAP] + ([spans[-1][1]] if size - spans[-1][1] >= LANG_GAP else [])
            if stops:
                cut = min(size, (stops[0] if self.langs else stops[-1]) + LANG_GAP / 2)
            elif have < CATCH_SEC:
                self.backlog = False
                return False
        if spans is None or spans:
            res = await self._transcribe(buf[:int(cut * SR)], detect=bool(self.langs))
            words = self._words(res, start, {"lang": res["language"]} if self.langs else {})
            await self._commit([{k: w[k] for k in ("start", "end", "word", "lang") if k in w} for w in words])
            if self.langs and self.open_utt:
                await self._close_utterance()
        n = int(cut * SR)
        self.audio = self.audio[n:]
        self.buf_start += n / SR
        self.last_tick_total = min(self.last_tick_total, self.total - int(self.tick_sec * SR))
        return True

    def progress(self) -> tuple:
        """마무리가 나아가고 있는지 견줄 값"""
        return len(self.utts), sum(u.get("tr") is not None for u in self.utts), round(self.committed_end, 2)

    def abandon(self) -> None:
        """마무리를 그만둔다: 지금까지 나온 글만 남기고 소리 파일을 닫는다"""
        for t in (self.tr_task, self.warm_task, self.spk_task, self.peek_task, *self.refine_jobs.values()):
            if t is not None:
                t.cancel()
        if self.langs:
            self._fill_untranslated()
        self.pcm.close()

    async def finish(self) -> None:
        """남은 오디오를 모두 확정하고 마지막 발화의 화자를 정한다."""
        if self.record_only:
            self.pcm.close()
            await self.http.aclose()
            return
        for _ in range(60):  # 방금 누른 전환: 이미 지난 소리가 있으면 그 언어로 받아쓰고 끝낸다
            if self.want is None or not self.ready or self.now < self.want["at"] + SWITCH_LOOK:
                break
            await self._switch()
            if self.want is not None and self.backlog:
                await self._tick()
            await asyncio.sleep(0.1 if self.want is not None else 0)
        if self.want is not None:
            self.notes, self.want = self.notes or self.want["view"] == "notes", None
        if self.langs:
            await self._drop_waiting()
        self.last_tick_total = -10 ** 9
        await self.tick(force=True)
        async with self.lock:
            await self._probe_end(count=False)
            await self._close_utterance()
            if self.langs:
                await asyncio.gather(self._finish_drafts(), self._finish_speakers())
            else:
                await self._recluster(force=True)
            self.tentative = ""
            self.prev_hyp = []
        self.pcm.close()
        if self.mode == "hybrid":
            try:
                await self.http.delete(f"{self.worker_url}/partial/{self.id}")
            except httpx.HTTPError:
                pass
        await self.http.aclose()

    # ---------- Apple 받아쓰기 ----------
    def _engine_log(self, to: str, why: str) -> str:
        """받아쓰기가 바뀐 때와 까닭을 서버 로그와 결과(live_stats)에 남긴다. 화면에 보일 짧은 글을 돌려준다"""
        at = f"{int(self.now) // 60}:{int(self.now) % 60:02d}"
        print(f"[voice-notes] {self.id} 받아쓰기 {at} → {to}: {why}")
        self.stats.setdefault("engine_log", []).append([round(self.now, 1), to, why[:80]])
        return f"{at} {why}"

    def _apple_cut(self) -> float:
        """아직 글이 되지 않은 소리의 시작 (오디오 초)"""
        return min(self.now, max(self.apple_t0, self.committed_end, self.apple_safe))

    def _refill(self, cut: float) -> None:
        """저장된 소리를 cut부터 새 Apple 세션에 다시 넣게 한다"""
        self.pcm.flush()
        with self.pcm_path.open("rb") as f:
            f.seek(int(cut * SR) * 2)
            self.apple_pending = bytearray(f.read())
        self.apple_t0, self.apple_close_at, self.next_start = int(cut * SR) / SR, None, None
        self.apple_out_at = self.apple_quiet_at = self.now
        self.stable = {"text": "", "at": self.now, "sent": False}
        self.tentative, self.tentative_lang = "", None

    async def _apple_trouble(self, reason: str) -> None:
        """Apple이 멈췄거나 오류를 냈다: 세션을 새로 열어 글이 없는 소리부터 다시 넣는다. 방금 그렇게 했으면 Whisper로 간다"""
        if self.apple_redo or self.now - self.apple_redo_at < APPLE_AGAIN_SEC:
            await self._apple_fallback(reason)
            return
        self.apple_redo_at = self.now
        res = await self._apple_close(b"")
        await self._apple_commit(res["segments"])  # 붙들고 있던 글
        if self.open_utt:
            await self._close_utterance()
        cut = self._apple_cut()
        self._refill(cut)
        if await self._apple_start():
            self.apple_redo = {"cut": cut, "at": self.now}
            self._engine_log("Apple 새 세션", reason)
            self.stats["apple_restarts"] = self.stats.get("apple_restarts", 0) + 1

    async def _redo_check(self, res: dict) -> bool:
        """새 세션이 다시 넣은 소리를 알아들었나. 글을 확정하고, 못 알아들었으면 그 자리부터 Whisper로 넘긴다"""
        redo, at = self.apple_redo, self.apple_redo["at"]
        changed = await self._apple_commit(res["segments"], before=at)
        later = any(self.apple_t0 + (w["start"] + w["end"]) / 2 >= at for seg in res["segments"] for w in seg["words"] if norm_word(w["word"]))
        since = self.now - at
        if not later and since < (10.0 if res["partial"] else APPLE_RETRY_SEC):
            return changed
        self.apple_redo = None
        if at - max(redo["cut"], self.committed_end) > APPLE_HOLE_SEC:
            await self._apple_fallback("Apple이 이 말을 받아쓰지 못해 Whisper로 이어 가요")
            return True
        return await self._apple_commit(res["segments"], after=at) or changed

    async def _apple_fallback(self, reason: str) -> None:
        """Apple 받아쓰기를 못 쓰게 됐다: 글이 없는 소리부터 Whisper(rolling)로 받아쓴다. 잠시 뒤 Apple을 다시 들려 본다 (_probe)"""
        self.apple_redo = None
        if self.open_utt:
            await self._close_utterance()
        cut = self._apple_cut()
        self.engine, self.engine_note = "whisper", self._engine_log("Whisper", reason)
        self.stats["engine_fallback"] = reason
        self.tick_sec = TRANSLATE_TICK_SEC if self.langs else TICK_SEC
        if not self.langs:
            # 일반 녹음: Apple로 도는 동안 utterance/hybrid의 VAD 상태를 쌓지 않았으니, 남은 부분은 rolling으로 받아쓴다
            self.mode = "rolling"
        # 메모리에는 끝 3초만 남아 있다: 저장된 소리에서 다시 읽는다 (Apple이 멈춰 있던 12초가 글에서 빠졌다)
        self.audio, self.buf_start = self.read_range(cut, self.now), cut
        self.last_tick_total, self.prev_hyp, self.backlog = int(cut * SR), [], True
        self.apple_pending = bytearray()
        self.tentative, self.tentative_lang = "", None
        self.apple_want = True
        self._back_later()
        if self.apple_open:
            await self._apple_drop()

    async def _apple_drop(self) -> None:
        self.apple_open = False
        try:
            await self.http.delete(f"{self.worker_url}/live/{self.id}", timeout=5)
        except httpx.HTTPError:
            pass

    # ---------- Whisper에서 Apple로 돌아가기 ----------
    def _back_later(self) -> None:
        self.apple_back_at = self.now + min(APPLE_BACK_SEC * 2 ** self.apple_tries, APPLE_BACK_MAX)

    async def _probe_end(self, count: bool = True) -> None:
        if self.probe is None:
            return
        self.probe, self.apple_pending = None, bytearray()
        self.apple_tries += count
        self._back_later()
        await self._apple_drop()

    async def _probe(self) -> bool:
        """Whisper로 받아쓰는 동안 새로 들어오는 소리를 Apple에도 들려 본다 (글은 버린다). 글이 나오면 쉬는 곳에서 돌아간다. 돌아갔으면 참"""
        if not self.apple_want or self.closing or self.want is not None:
            return False
        p = self.probe
        if p is None:
            if self.now < self.apple_back_at or self.apple_tries >= APPLE_BACK_TRIES or self.backlog:
                return False
            try:
                r = await self.http.post(f"{self.worker_url}/live/open", data={"sid": self.id, "langs": ",".join(self.apple_langs)}, timeout=20)
                r.raise_for_status()
            except httpx.HTTPError:
                self.apple_tries += 1
                self._back_later()
                return False
            self.apple_pending, self.probe = bytearray(), {"at": self.now, "ok": 0.0}
            return False
        body, self.apple_pending = bytes(self.apple_pending), bytearray()
        try:
            r = await self.http.post(f"{self.worker_url}/live/{self.id}/audio", content=self._apple_body(body), params={"finalize": 0}, timeout=10)
            r.raise_for_status()
            res = r.json()
        except httpx.HTTPError:
            res = {"error": "연결"}
        if res.get("error"):
            await self._probe_end()
            return False
        said = "".join(w["word"] for seg in res["segments"] for w in seg["words"]) + res["partial"]
        if not p["ok"] and len(norm_word(said)) >= 4:
            p["ok"] = self.now
        since = self.now - p["at"]
        if not p["ok"]:
            if since > APPLE_PROBE_SEC and self.committed_end > p["at"] + 1.0:  # Whisper는 말을 받아썼다
                await self._probe_end()
            elif since > APPLE_PROBE_IDLE:
                await self._probe_end(count=False)
            return False
        if self.backlog:
            return False
        calm = not self.prev_hyp and not self.open_utt and self.activity == "silence"
        if not calm and self.now - p["ok"] < 10.0:
            return False
        # 여기서 바꾼다. Whisper가 확정하지 않은 소리는 Apple이 처음부터 다시 듣는다
        if self.open_utt:
            await self._close_utterance()
        cut = min(self.now, max(self.committed_end, self.buf_start))
        if not calm:
            cut = max(cut, self._quiet_point(cut))
        self.prev_hyp = []
        await self._probe_end()
        self.engine, self.apple_want = "apple", False
        self._refill(cut)
        self.apple_safe = cut
        self.engine_note = self._engine_log("Apple", "Apple로 돌아왔어요")
        self.stats["apple_backs"] = self.stats.get("apple_backs", 0) + 1
        return True

    def _apple_body(self, body: bytes) -> bytes:
        if not APPLE_GAIN or self.gain <= 1.0:
            return body
        return (self._louder(np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768.0) * 32767).astype("<i2").tobytes()

    async def _apple_eos(self) -> bool:
        """말소리 뒤에 APPLE_EOS_GAP 넘게 조용한가 (EOS_CHECK_SEC마다 최근 2.5초를 워커 /vad로 본다).
        Apple은 말이 끝나도 스스로는 몇 초씩 확정을 미뤄서, 서버가 말 끝을 알려 줘야 바로 확정한다"""
        if self.now - self.apple_eos_checked < EOS_CHECK_SEC or len(self.audio) < SR:
            return False
        self.apple_eos_checked = self.now
        tail = self.audio[-int(2.5 * SR):]
        spans = await self._speech_spans(tail)
        if not spans:
            if spans is not None:
                self.activity, self.apple_quiet_at = "silence", self.now
                if not self.tentative and not self.apple_redo:
                    self.apple_safe = max(self.apple_safe, self.now - len(tail) / SR)
            return False
        self.activity = "transcribing"
        end = self.now - (len(tail) / SR - spans[-1][1])  # 마지막 말소리 끝 (오디오 초)
        if self.now - end < APPLE_EOS_GAP:
            if not self.apple_redo and self.now - max(self.apple_out_at, self.apple_quiet_at) > APPLE_STALL_SEC:
                await self._apple_trouble("말소리가 있는데 Apple이 글을 내지 않아요")
            return False
        if end <= self.apple_eos_at + 0.1:
            return False
        self.apple_eos_at = end
        return True

    async def _apple_start(self) -> bool:
        try:
            r = await self.http.post(f"{self.worker_url}/live/open", data={"sid": self.id, "langs": ",".join(self.apple_langs)}, timeout=20)
            if r.status_code != 200:
                await self._apple_fallback(f"Apple 받아쓰기를 시작하지 못했어요: {r.text[:120]}")
                return False
        except httpx.HTTPError as e:
            await self._apple_fallback(f"Apple 받아쓰기를 시작하지 못했어요: {e}")
            return False
        self.apple_open, self.apple_out_at, self.backlog = True, self.now, False
        return True

    async def _apple_close(self, body: bytes) -> dict:
        """남은 소리를 넘기고 세션을 닫아 남은 글을 모두 확정한다. 마지막 글을 받지 못했으면 cut이 참"""
        self.apple_open, got = False, []
        try:
            if body := self._apple_body(body):  # 이 답에 이미 확정된 글이 들어 있을 수 있다 (닫을 때는 다시 주지 않는다)
                r = await self.http.post(f"{self.worker_url}/live/{self.id}/audio", content=body, timeout=10)
                got = r.json().get("segments") or [] if r.status_code == 200 else []
            r = await self.http.delete(f"{self.worker_url}/live/{self.id}", timeout=30)
            r.raise_for_status()
            return {"segments": got + (r.json().get("segments") or [])}
        except httpx.HTTPError as e:
            print(f"[voice-notes] {self.id} Apple 받아쓰기 마무리 실패: {e}")
            return {"segments": got, "cut": True}

    async def _tick_apple(self, force: bool) -> bool:
        if self.apple_done:
            return False
        if not self.apple_open and not await self._apple_start():
            return False
        if force:
            # 녹음 끝: 남은 소리를 넘기고 세션을 닫아 남은 글을 모두 확정한다
            body, self.apple_pending = bytes(self.apple_pending), bytearray()
            res = await self._apple_close(body)
            if self.apple_redo:
                self.apple_redo["at"] = min(self.apple_redo["at"], self.now - APPLE_RETRY_SEC)
                await self._redo_check({"segments": res["segments"], "partial": ""})
                if self.engine != "apple":
                    return True  # 남은 소리는 Whisper로 마저 받아쓴다
            else:
                await self._apple_commit(res["segments"])
            self.apple_done = True
            self.tentative = ""
            if self.open_utt:
                await self._close_utterance()
            return True
        # 소리는 다른 일과 상관없이 바로 넘긴다 (임시 글자가 늦지 않게)
        eos = await self._apple_eos()
        if self.engine != "apple" or not self.apple_open:
            return False
        due = None if eos or not self.langs else self._stable_due()  # 회의 녹음도 langs(회의 언어)가 있다
        if due is not None:  # 중간 결과가 그대로였다: 글자가 마지막으로 바뀐 때까지 확정시킨다
            self.apple_eos_at = max(self.apple_eos_at, due)
            self.stats["stable_commits"] = self.stats.get("stable_commits", 0) + 1
        body, self.apple_pending = bytes(self.apple_pending), bytearray()
        through = self.apple_eos_at + APPLE_EOS_PAD if eos else due or 0.0
        try:
            r = await self.http.post(f"{self.worker_url}/live/{self.id}/audio", content=self._apple_body(body),
                                     params={"finalize": round(max(0.0, through - self.apple_t0), 3)},
                                     timeout=10)
        except httpx.HTTPError as e:
            await self._apple_trouble(f"Apple 받아쓰기 연결이 끊겼어요: {e}")
            return False
        if r.status_code != 200 or r.json().get("error"):
            await self._apple_trouble(f"Apple 받아쓰기 오류: {(r.json().get('error') if r.status_code == 200 else r.text)[:120]}")
            return False
        if eos or due is not None:
            self.apple_close_at = self.apple_eos_at if eos else due
            if eos:
                self.stats["eos_commits"] = self.stats.get("eos_commits", 0) + 1
        res = r.json()
        self.stats["ticks"] += 1
        if self.apple_redo:
            changed = await self._redo_check(res)
            if self.engine != "apple":
                return True
        else:
            changed = await self._apple_commit(res["segments"])
        if res["partial"] != self.tentative:
            self.tentative, changed = res["partial"], True
        self.tentative_lang = res.get("partial_lang") if res["partial"] else None
        self.tentative_conf = res.get("partial_conf")
        self.tentative_sure = res.get("partial_sure", True)
        if res["segments"] or res["partial"]:
            self.apple_out_at = self.now
        if res.get("lang") in self.apple_langs:
            self.lang_cur = res["lang"]
        # 말 끝까지 확정됐으면(또는 확정이 2초 넘게 안 오면) 발화를 닫아 번역으로 넘긴다
        if self.apple_close_at is not None and self.open_utt and (
                self.committed_end >= self.apple_close_at - 0.3 or self.now - self.apple_close_at > 2.0):
            await self._close_utterance()
            self.apple_close_at, changed = None, True
        elif self.apple_close_at is not None and not self.open_utt and self.now - self.apple_close_at > 2.0:
            self.apple_close_at = None
        # 받아쓰기는 워커가 하므로 메모리 버퍼는 말 끝 확인에 필요한 만큼만 남긴다
        keep = len(self.audio) - 3 * SR
        if keep > 0:
            self.audio = self.audio[keep:]
            self.buf_start += keep / SR
        return changed

    def _stable_due(self) -> float | None:
        """번역 녹음: Apple 중간 결과의 글자가 STABLE_SEC(짧으면 SHORT_WAIT_SEC) 동안 그대로였으면 글자가 마지막으로 바뀐 때(오디오 초).
        한 번 보낸 글자는 다시 보내지 않는다 (글자가 바뀔 때까지)"""
        t = self.tentative.strip()
        if t != self.stable["text"]:
            self.stable = {"text": t, "at": self.now, "sent": False}
            return None
        if not norm_word(t) or self.stable["sent"]:
            return None
        lang = self.tentative_lang or self.lang_cur
        short = len(t.split()) < 2 if lang == "en" else len(norm_word(t)) < 4
        if self.now - self.stable["at"] < (SHORT_WAIT_SEC if short else STABLE_SEC):
            return None
        self.stable["sent"] = True
        return self.stable["at"]

    async def _apple_commit(self, segments: list[dict], before: float = float("inf"), after: float = 0.0) -> bool:
        """워커가 확정한 글. before(after): 이 시각 뒤(앞)의 낱말은 뺀다. before: 이 시각 뒤의 낱말은 버린다 (전환할 때 새 세션이 그 소리를 다시 듣는다)"""
        # 같은 소리를 두 번 주지 않는 건 워커가 맡는다. 여기서 확정 끝 시각으로 거르면, 한국어 쪽 단어가 영어 말소리까지
        # 길게 걸쳐 끝 시각이 뒤로 밀렸을 때 뒤이은 영어 단어가 버려졌다
        words = []
        for seg in segments:
            for w in seg["words"]:
                if norm_word(w["word"]) and after <= self.apple_t0 + (w["start"] + w["end"]) / 2 < before:
                    words.append({"start": w["start"] + self.apple_t0, "end": w["end"] + self.apple_t0, "word": w["word"], "lang": seg["lang"],
                                  **({"conf": w["conf"]} if "conf" in w else {})})
        if not words:
            return False
        await self._commit(words)
        return True

    def update_message(self) -> dict | None:
        k = len(self.lines) if self.dirty_from is None else self.dirty_from
        self.dirty_from = None
        return {
            "type": "update",
            "from": k,
            "lines": self.lines[k:],
            "open": {"speaker": self.open_speaker, "text": "".join(w["word"] for w in self.open_utt).strip()},
            "tentative": self.tentative,
            "engine": self.engine, "engine_note": self.engine_note,
            **({"lang": self._live_lang(), "draft": self.draft["tr"], "names": self.speaker_names()} if self.langs else {}),
            "audio_sec": round(self.now, 2),
            "committed_end": round(self.committed_end, 2),
        }

    def snapshot(self) -> dict:
        """처음부터 지금까지의 글 전부. 다음에 보낼 줄 번호(dirty_from)는 건드리지 않아 다른 화면이 놓치는 줄이 없다"""
        k = self.dirty_from
        msg = {**self.update_message(), "from": 0, "lines": self.lines}
        self.dirty_from = k
        return msg

    def transcript_text(self) -> str:
        if len({ln["speaker"] for ln in self.lines}) >= 2:
            return "\n".join(f"[화자 {ln['speaker']}] {ln['text']}" for ln in self.lines)
        return " ".join(ln["text"] for ln in self.lines).strip()

    def notes_result(self) -> dict:
        """회의 녹음이 끝난 뒤의 transcript json. 텍스트 만들기(Whisper + 화자 나누기) 결과와 같은 꼴(lines, words, speakers …)이라
        화자 바꾸기·줄 고치기·목소리 등록·다시 맞추기·요약이 그대로 쓴다. 한국어 줄에는 번역(tr)이 없다"""
        lines = []
        for ln in self.lines:
            d = {k: ln[k] for k in ("speaker", "start", "end", "text", "lang", "tr", "fix", "nuance") if k in ln}
            if d.get("lang", "ko") == "ko":
                for k in ("tr", "fix", "nuance"):
                    d.pop(k, None)
                if len(self.all_langs) < 2:
                    d.pop("lang", None)
            else:
                d["tr_lang"] = "ko"
            lines.append(d)
        words: list[dict] = []
        for u in self.utts:
            ws = [dict(w) for w in u.get("ws") or []] if u["text"] else []
            if ws and words and not ws[0]["word"][:1].isspace():
                ws[0]["word"] = " " + ws[0]["word"]  # 발화 사이 띄어쓰기 (줄 글 = 낱말을 이은 것)
            words += ws
        confs = [(u["conf"], len(norm_word(u["text"]))) for u in self.utts if "conf" in u and u["text"]]
        conf = round(sum(c * n for c, n in confs) / max(1, sum(n for _, n in confs)), 3) if confs else None  # Apple의 확신 (0~1)
        return {"text": " ".join(ln["text"] for ln in lines), "lines": lines, "words": words,
                "speakers": len({ln["speaker"] for ln in lines}), "duration": round(self.now, 3),
                "live": {"engine": self.engine, **({"conf": conf} if conf is not None else {}), **({"engine_note": self.engine_note} if self.engine_note else {})},
                **({"stt_langs": self.all_langs} if len(self.all_langs) > 1 else {}),
                **({"modes": self.modes} if len(self.modes) > 1 else {})}
