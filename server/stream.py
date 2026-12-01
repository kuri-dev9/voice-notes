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
import time
import wave
from pathlib import Path

import httpx
import numpy as np

from server import glossary_fix

SR = 16000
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


def norm_word(w: str) -> str:
    return re.sub(r"[^\w]|_", "", w).lower()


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
                 spk_sim: float = 0.0, glossary: str = "", terms: list[dict] | None = None, record_only: bool = False):
        self.glossary = glossary
        # 저전력 모드: 오디오만 저장하고 받아쓰기·화자 판별은 전혀 하지 않는다 (멈춘 뒤 정밀 처리만)
        self.record_only = record_only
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
        self.speakers = OnlineSpeakers(num_speakers, spk_sim or SPK_SIM)
        self.num_speakers = num_speakers
        self.utts: list[dict] = []          # 화자를 정한 발화 {start, end, text, emb(없으면 None), speaker}
        self.last_recluster = 0.0
        self.reclustered_n = 0
        self.last_speaker: int | None = None
        self.stats = {"ticks": 0, "vad_skips": 0, "repeat_drops": 0, "stt_sec": 0.0, "embeds": 0, "errors": 0, "reclusters": 0, "relabels": 0,
                      "recluster_sec": 0.0, "recluster_max_sec": 0.0}
        # utterance 방식: 소리 크기로 말소리/쉼을 나눈다. 잡음 바닥은 최근 100ms RMS들의 하위 10%로 계속 추정한다
        self.mode = MODE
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
        self.activity = "listening"  # 화면 표시용: listening(시작) | transcribing(말이 있어 받아쓰는 중) | silence(조용함)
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

    # ---------- 워커 호출 ----------
    async def _transcribe(self, samples: np.ndarray) -> dict:
        # 힌트 = 용어집 + 직전에 확정된 말 끝부분. Whisper는 힌트의 뒤쪽 약 220토큰만 쓰므로
        # 용어집이 잘리지 않게 직전 문맥은 짧게 둔다.
        tail = "".join(w["word"] for w in self.committed[-20:]).strip()
        for raw in self._repeated():  # 지어낸 반복 문장이 힌트로 다시 들어가 같은 문장을 부르지 않게
            tail = tail.replace(raw, "")
        tail = re.sub(r" +", " ", tail).strip()[-80:]
        glossary = self.glossary if self.now >= self.glossary_off_until else ""
        prompt = f"{glossary} {tail}".strip()
        r = await self.http.post(
            f"{self.worker_url}/transcribe",
            files={"audio": ("buf.wav", wav_bytes(samples), "audio/wav")},
            data={"language": "ko", "word_timestamps": "true", "initial_prompt": prompt, "priority": "live",
                  "vad_gain": f"{self.vad_gain():.4f}"},
        )
        r.raise_for_status()
        out = r.json()
        # 워커가 힌트를 거부했다(힌트 때문에 엉뚱한 말이 나와 힌트 없이 다시 받아씀) = 용어집이 지금 대화 주제와 다르다.
        # 매 틱마다 두 번씩 받아쓰면 실시간이 밀리므로 한동안 용어집 없이 직전 문맥만 힌트로 준다.
        if glossary and out.get("prompt_rejected"):
            self.glossary_off_until = self.now + GLOSSARY_RETRY_SEC
        return out

    async def _embed(self, samples: np.ndarray) -> np.ndarray:
        r = await self.http.post(
            f"{self.worker_url}/embed",
            files={"audio": ("utt.wav", wav_bytes(samples), "audio/wav")},
            data={"priority": "live"},
        )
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

    async def _close_utterance(self) -> None:
        utt, self.open_utt, self.open_speaker = self.open_utt, [], None
        if not utt:
            return
        start, end = utt[0]["start"], utt[-1]["end"]
        emb = None
        if end - start >= MIN_EMBED_SEC or self.last_speaker is None:
            emb = await self._embed(self.read_range(start, end))
            speaker = self.speakers.assign(emb)
        else:
            speaker = self.last_speaker
        self.utts.append({"start": round(start, 3), "end": round(end, 3),
                          "text": "".join(w["word"] for w in utt).strip(), "emb": emb, "speaker": speaker})
        self._add_line(speaker, utt)
        await self._recluster()

    async def _recluster(self, force: bool = False) -> None:
        idx = [i for i, u in enumerate(self.utts) if u["emb"] is not None]
        if len(idx) < 2 or len(idx) == self.reclustered_n:
            return
        if not force and self.now - self.last_recluster < RECLUSTER_SEC:
            return
        self.last_recluster, self.reclustered_n = self.now, len(idx)
        t0 = time.perf_counter()
        try:
            r = await self.http.post(f"{self.worker_url}/cluster", json={
                "embeddings": [[round(float(x), 5) for x in self.utts[i]["emb"]] for i in idx],
                "num_speakers": self.num_speakers, "threshold": SPK_THRESHOLD})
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
            order.setdefault(labels[i], len(order) + 1)
        prev = 1
        for i, u in enumerate(self.utts):
            # 임베딩이 없는 짧은 발화는 바로 앞 발화의 화자를 따른다 (처음 정할 때와 같은 규칙)
            new = order[labels[i]] if i in labels else prev
            if new != u["speaker"]:
                self.stats["relabels"] += 1
            u["speaker"] = prev = new
        groups = [[self.utts[i]["emb"] for i in idx if order[labels[i]] == k] for k in range(1, len(order) + 1)]
        self.speakers.reset([np.mean(g, axis=0) for g in groups], [len(g) for g in groups])
        self.last_speaker = self.utts[-1]["speaker"]
        self._rebuild_lines()

    def _rebuild_lines(self) -> None:
        lines: list[dict] = []
        for u in self.utts:
            last = lines[-1] if lines else None
            if last and last["speaker"] == u["speaker"] and u["start"] - last["end"] < LINE_GAP:
                last["text"] = (last["text"] + " " + u["text"]).strip()
                last["end"] = u["end"]
            else:
                lines.append({"speaker": u["speaker"], "start": u["start"], "end": u["end"], "text": u["text"]})
        k = next((i for i, (a, b) in enumerate(zip(self.lines, lines)) if a != b), min(len(self.lines), len(lines)))
        if k < max(len(self.lines), len(lines)):
            self._mark_dirty(k)
        self.lines = lines

    async def _commit(self, words: list[dict]) -> None:
        for w in words:
            if self.open_utt and w["start"] - self.open_utt[-1]["end"] > CHUNK_GAP:
                await self._close_utterance()
            self.open_utt.append(w)
            self.committed.append(w)
            self.committed_end = w["end"]
        self.committed = self.committed[-50:]
        # 길어지는 발화는 끝나기 전에 임시 화자를 먼저 보여준다 (군집 중심은 건드리지 않음)
        if self.open_utt and self.open_speaker is None:
            s, e = self.open_utt[0]["start"], self.open_utt[-1]["end"]
            if e - s >= PEEK_SEC:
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
        self.stats["ticks"] += 1
        self.stats["stt_sec"] += res.get("elapsed", 0)
        words = []
        for seg in res["segments"]:
            if seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -1.0:
                continue
            for w in seg["words"]:
                if norm_word(w["word"]):
                    words.append({"start": w["start"] + a, "end": w["end"] + a, "word": w["word"]})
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
        if self.record_only:
            return False
        if self.mode in ("utterance", "hybrid"):
            async with self.lock:
                return await self._tick_utterance(force)
        async with self.lock:
            new = self.total - self.last_tick_total
            # 발화가 끝났는지(쉼이 이어지는지)는 전사 없이도 판단할 수 있다
            if (not force and self.open_utt and not self.prev_hyp
                    and self.now - self.open_utt[-1]["end"] > CHUNK_GAP + TICK_SEC):
                await self._close_utterance()
                return True
            if not force and new < TICK_SEC * SR:
                return False
            self.last_tick_total = self.total
            buf, start = self.audio.copy(), self.buf_start
            if len(buf) < int(0.3 * SR):
                return False

            if not force and not self.prev_hyp and new and float(np.sqrt(np.mean(buf[-new:] ** 2))) < SILENCE_RMS:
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

            self.activity = "transcribing"
            res = await self._transcribe(buf)
            self.stats["ticks"] += 1
            self.stats["stt_sec"] += res.get("elapsed", 0)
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
                    words.append({"start": w["start"] + start, "end": w["end"] + start, "word": w["word"],
                                  "seg_end": i == len(seg_words) - 1, "seg_norm": sn, "seg_text": seg["text"].strip()})
            words = self._drop_overlap(words)

            if force:
                n = len(words)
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
            await self._commit([{k: w[k] for k in ("start", "end", "word")} for w in words[:n]])
            self.prev_hyp = words[n:]
            self.tentative = "".join(w["word"] for w in self.prev_hyp).strip()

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

    async def finish(self) -> None:
        """남은 오디오를 모두 확정하고 마지막 발화의 화자를 정한다."""
        if self.record_only:
            self.pcm.close()
            await self.http.aclose()
            return
        self.last_tick_total = -10 ** 9
        await self.tick(force=True)
        async with self.lock:
            await self._close_utterance()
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

    def update_message(self) -> dict | None:
        k = len(self.lines) if self.dirty_from is None else self.dirty_from
        self.dirty_from = None
        return {
            "type": "update",
            "from": k,
            "lines": self.lines[k:],
            "open": {"speaker": self.open_speaker, "text": "".join(w["word"] for w in self.open_utt).strip()},
            "tentative": self.tentative,
            "audio_sec": round(self.now, 2),
            "committed_end": round(self.committed_end, 2),
        }

    def transcript_text(self) -> str:
        if len({ln["speaker"] for ln in self.lines}) >= 2:
            return "\n".join(f"[화자 {ln['speaker']}] {ln['text']}" for ln in self.lines)
        return " ".join(ln["text"] for ln in self.lines).strip()
