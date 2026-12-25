"""화자 분리: 말소리 구간을 짧은 창으로 잘라 화자 임베딩을 뽑고 군집화한 뒤, 단어마다 화자를 붙인다.

화자 특징 모델은 3D-Speaker CAM++(sherpa-onnx, CPU)가 기본이다 (WORKER_SPK_MODEL=ecapa면 예전 SpeechBrain ECAPA).
정답 화자가 있는 합성 대화 5개 × 깨끗한/잡음/사무실 흉내에서 ECAPA보다 화자 정확도가 높았다
(자동 81→84%, 인원 지정 83→88%, 사무실 흉내 66→76%). 비교: bench/scripts/diar_compare.py

pyannote(약관 동의 + HF 토큰 필요) 없이 동작한다. 단어 단위로 붙이기 때문에
Whisper 구간 하나 안에서 화자가 바뀌어도 나눠서 표시할 수 있다.
"""
import os
import threading
import urllib.request
from pathlib import Path

import numpy as np
from sklearn.cluster import AgglomerativeClustering

from worker import cancel
from worker.paths import native

try:
    import torch
except ImportError:  # Windows에는 깔지 않는다: 기본 모델(CAM++)은 torch 없이 돈다
    torch = None

SR = 16000
WIN = 2.0    # 임베딩 창 길이(초). 1.5초는 화자 구분 경계값 근처에서 결과가 흔들려서 늘렸다
HOP = 1.0    # 창 간격(초)
MIN_WIN = 1.0  # 이보다 짧은 말소리 구간은 앞뒤를 넓혀서 임베딩한다
MODEL = os.environ.get("WORKER_SPK_MODEL", "campp")
CAMPP_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")
CAMPP_PATH = Path(__file__).resolve().parent.parent / "data" / "worker" / "models" / "spk" / CAMPP_URL.rsplit("/", 1)[1]
# 군집을 합치는 코사인 거리 기준. 클수록 화자를 적게(합쳐서) 본다. 모델마다 거리 분포가 달라 따로 잡았다
# (ECAPA 0.6~0.65에서 안정, CAM++는 0.30~0.90을 훑어 0.54가 가장 좋았다)
THRESHOLD = float(os.environ.get("WORKER_SPK_THRESHOLD", "0.54" if MODEL == "campp" else "0.62"))

_encoder = None
_campp = None
_campp_lock = threading.Lock()


def device() -> str:
    return "mps" if torch and torch.backends.mps.is_available() else "cpu"


def load_encoder(savedir: str):
    global _encoder, _campp
    if MODEL == "campp":
        import sherpa_onnx
        if not CAMPP_PATH.exists():
            CAMPP_PATH.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(CAMPP_URL, CAMPP_PATH)
        _campp = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=native(CAMPP_PATH), num_threads=4))
        return
    from speechbrain.inference.speaker import EncoderClassifier

    _encoder = EncoderClassifier.from_hparams(
        source="speechbrain/spkrec-ecapa-voxceleb", savedir=savedir, run_opts={"device": device()}
    )


def _speech_regions(words: list[dict], max_gap: float = 0.3) -> list[tuple[float, float]]:
    regions: list[list[float]] = []
    for w in words:
        if regions and w["start"] - regions[-1][1] <= max_gap:
            regions[-1][1] = max(regions[-1][1], w["end"])
        else:
            regions.append([w["start"], w["end"]])
    return [(s, e) for s, e in regions]


def _windows(regions, total: float, win: float | None = None, hop: float | None = None) -> list[tuple[float, float]]:
    """win·hop을 비우면 WIN·HOP (등록한 목소리와 견줄 때는 더 짧게 본다)"""
    win, hop = win or WIN, hop or HOP
    wins = []
    for s, e in regions:
        if e - s < MIN_WIN:
            c = (s + e) / 2
            wins.append((max(0.0, c - MIN_WIN / 2), min(total, c + MIN_WIN / 2)))
            continue
        t = s
        while t + win < e:
            wins.append((t, t + win))
            t += hop
        wins.append((max(s, e - win), e))  # 구간 끝부분이 빠지지 않도록 마지막 창은 끝에 맞춘다
    return wins


_inference = torch.inference_mode() if torch else lambda f: f


def _campp_embed(clip: np.ndarray) -> np.ndarray:
    cancel.check()
    st = _campp.create_stream()
    st.accept_waveform(SR, np.ascontiguousarray(clip, dtype=np.float32))
    st.input_finished()
    with _campp_lock:  # 실시간 화자 판별(GPU 줄 밖)과 정밀 처리가 같이 부를 수 있다
        return np.asarray(_campp.compute(st), dtype=np.float32)


@_inference
def _embed(audio: np.ndarray, wins) -> np.ndarray:
    if _campp is not None:
        embs = np.stack([_campp_embed(audio[int(s * SR):int(e * SR)]) for s, e in wins])
        return embs / np.linalg.norm(embs, axis=1, keepdims=True)
    dev = device()
    embs = []
    for s, e in wins:
        cancel.check()
        clip = torch.from_numpy(audio[int(s * SR):int(e * SR)]).unsqueeze(0).to(dev)
        embs.append(_encoder.encode_batch(clip).squeeze().float().cpu().numpy())
    embs = np.stack(embs)
    return embs / np.linalg.norm(embs, axis=1, keepdims=True)


@_inference
def embed_one(audio: np.ndarray) -> np.ndarray:
    """발화 하나 전체의 임베딩. 너무 짧으면 MIN_WIN까지 0으로 채운다."""
    if len(audio) < int(MIN_WIN * SR):
        audio = np.pad(audio, (0, int(MIN_WIN * SR) - len(audio)))
    if _campp is not None:
        e = _campp_embed(audio)
        return e / np.linalg.norm(e)
    clip = torch.from_numpy(audio.astype(np.float32)).unsqueeze(0).to(device())
    e = _encoder.encode_batch(clip).squeeze().float().cpu().numpy()
    return e / np.linalg.norm(e)


def _centroids(embs: np.ndarray, labels: np.ndarray, ids) -> np.ndarray:
    c = np.stack([embs[labels == i].mean(axis=0) for i in ids])
    return c / np.linalg.norm(c, axis=1, keepdims=True)


def _voices(embs: np.ndarray, threshold: float) -> np.ndarray:
    """창 임베딩을 "목소리 묶음"으로 나눈다 (화자 수를 맞추기 전 단계). 창마다 묶음 번호를 돌려준다."""
    if len(embs) == 1:
        return np.zeros(1, dtype=int)
    labels = AgglomerativeClustering(
        n_clusters=None, distance_threshold=threshold, metric="cosine", linkage="average"
    ).fit_predict(embs)

    # 창 몇 개짜리 자투리 군집(기침, 겹친 말, 잡음 등)은 별도 화자로 보지 않고 가장 가까운 큰 군집에 붙인다.
    # 화자 수를 강제로 맞추기 전에 해야, 자투리가 한 자리를 차지해 실제 화자 둘이 합쳐지는 일이 없다.
    ids, counts = np.unique(labels, return_counts=True)
    big = ids[counts >= max(3, int(0.03 * len(embs)))]
    if 0 < len(big) < len(ids):
        cent = _centroids(embs, labels, big)
        for i in np.where(~np.isin(labels, big))[0]:
            labels[i] = big[np.argmax(cent @ embs[i])]
    # 묶음 번호를 0부터 빈틈없이 다시 매긴다
    return np.unique(labels, return_inverse=True)[1]


def merge_voices(means: np.ndarray, counts: np.ndarray, num_speakers: int) -> np.ndarray:
    """목소리 묶음(묶음마다 창 임베딩 평균과 창 개수)을 화자 num_speakers명으로 합친다. 묶음마다 화자 번호를 돌려준다.

    더 많이 나뉘었으면 가장 비슷한 두 화자를 하나씩 합친다. 합친 화자의 중심은 창 개수로 가중한 평균이라
    창 임베딩 전체를 다시 평균 내는 것과 같다. 0이면 합치지 않는다.
    적게 나뉜 경우는 억지로 쪼개지 않는다 (다른 사람을 같은 사람으로 본 건 임베딩상 구분이 어렵다는 뜻).
    """
    group = np.arange(len(means))
    sums = means * counts[:, None]
    while num_speakers > 0 and len(ids := np.unique(group)) > num_speakers:
        cent = np.stack([sums[group == i].sum(axis=0) for i in ids])
        cent /= np.linalg.norm(cent, axis=1, keepdims=True)
        sim = cent @ cent.T
        np.fill_diagonal(sim, -1)
        a, b = np.unravel_index(np.argmax(sim), sim.shape)
        group[group == ids[b]] = ids[a]
    return group


def _voice_stats(embs: np.ndarray, voices: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ids = np.arange(voices.max() + 1)
    return np.stack([embs[voices == i].mean(axis=0) for i in ids]), np.bincount(voices)


def _cluster(embs: np.ndarray, num_speakers: int, threshold: float) -> np.ndarray:
    voices = _voices(embs, threshold)
    return merge_voices(*_voice_stats(embs, voices), num_speakers)[voices]


def _merge_small(embs: np.ndarray, labels: np.ndarray, min_size: int) -> np.ndarray:
    """가장 작은 묶음부터 하나씩 가장 가까운 묶음에 합친다. _voices처럼 자투리를 한꺼번에 큰 묶음에 붙이면,
    사무실처럼 멀리서 들린 소리에서 다른 사람들의 작은 묶음이 모두 첫 화자에게 몰려 1명이 됐다"""
    labels = np.unique(labels, return_inverse=True)[1]
    while True:
        ids, cnt = np.unique(labels, return_counts=True)
        if len(ids) <= 1 or cnt.min() >= min_size:
            return np.unique(labels, return_inverse=True)[1]
        small = ids[np.argmin(cnt)]
        others = ids[ids != small]
        cent = _centroids(embs, labels, others)
        c = embs[labels == small].mean(axis=0)
        labels[labels == small] = others[int(np.argmax(cent @ (c / np.linalg.norm(c))))]


def cluster_utterances(embs: np.ndarray, num_speakers: int, threshold: float) -> np.ndarray:
    """실시간 화자 다시 묶기(발화마다 임베딩 하나). 녹음 전에 인원을 골랐으면 그 수로 묶고, 아니면 거리 기준으로 묶은 뒤
    발화가 12개 이상 쌓였을 때 3% 미만(최소 2개) 묶음을 차례로 가까운 묶음에 합친다.
    예전(_cluster)은 인원을 상한으로만 쓰고 자투리를 한꺼번에 흡수해서, 사무실 녹음에서 중간부터 끝까지 1명이 됐다"""
    if len(embs) < 2:
        return np.zeros(len(embs), dtype=int)
    if num_speakers and len(embs) >= num_speakers:
        return AgglomerativeClustering(n_clusters=num_speakers, metric="cosine", linkage="average").fit_predict(embs)
    labels = AgglomerativeClustering(n_clusters=None, distance_threshold=threshold, metric="cosine",
                                     linkage="average").fit_predict(embs)
    return _merge_small(embs, labels, max(2, int(0.03 * len(embs))) if len(embs) >= 12 else 1)


def _smooth(labels: list[int], words: list[dict]) -> list[int]:
    # 양옆이 같은 화자인데 가운데 1~2단어(0.6초 미만)만 다르면 오분류로 보고 양옆에 맞춘다.
    out = labels[:]
    i = 0
    while i < len(out):
        j = i
        while j + 1 < len(out) and out[j + 1] == out[i]:
            j += 1
        if 0 < i and j + 1 < len(out) and out[i - 1] == out[j + 1]:
            if j - i + 1 <= 2 and words[j]["end"] - words[i]["start"] < 0.6:
                for k in range(i, j + 1):
                    out[k] = out[i - 1]
        i = j + 1
    return out


def build_lines(words: list[dict], labels: list[int]) -> list[dict]:
    """단어마다 붙은 화자 라벨로 발화 줄을 만든다. 처음 등장한 순서대로 화자 1, 2, ... 번호를 다시 매긴다."""
    labels = _smooth(labels, words)
    order: dict[int, int] = {}
    lines: list[dict] = []
    for w, lab in zip(words, labels):
        spk = order.setdefault(lab, len(order) + 1)
        # 여러 언어로 받아쓴 결과(단어에 lang이 있음)는 언어가 바뀌면 같은 화자라도 줄을 나눈다 (줄마다 번역이 하나씩 붙는다)
        if lines and lines[-1]["speaker"] == spk and lines[-1].get("lang") == w.get("lang"):
            lines[-1]["end"] = w["end"]
            lines[-1]["text"] += w["word"]
        else:
            lines.append({"speaker": spk, "start": w["start"], "end": w["end"], "text": w["word"],
                          **({"lang": w["lang"]} if w.get("lang") else {})})
    for ln in lines:
        ln["text"] = ln["text"].strip()
        ln["start"], ln["end"] = round(ln["start"], 3), round(ln["end"], 3)
    return lines


def regroup(voices: list[dict], words: list[dict], num_speakers: int) -> list[dict]:
    """저장해 둔 목소리 묶음과 단어별 묶음 번호로 화자 수만 바꿔 발화 줄을 다시 만든다 (받아쓰기·임베딩 없음)."""
    if not words:
        return []
    means = np.asarray([v["mean"] for v in voices], dtype=np.float32)
    counts = np.asarray([v["count"] for v in voices])
    group = merge_voices(means, counts, num_speakers)
    return build_lines(words, [int(group[w["voice"]]) for w in words])


def diarize_full(audio: np.ndarray, segments: list[dict], num_speakers: int = 0,
                 threshold: float | None = None) -> dict:
    """Whisper 구간(단어 타임스탬프 포함)을 받아 화자별 발화 줄과, 나중에 화자 수를 바꿀 때 쓸 목소리 묶음을 돌려준다.

    voices: 묶음마다 창 임베딩 평균(정규화 전)과 창 개수. words: 단어마다 목소리 묶음 번호.
    """
    words = [w for s in segments for w in s["words"] if w["word"].strip()]
    if not words:
        return {"lines": [], "voices": [], "words": []}
    wins = _windows(_speech_regions(words), len(audio) / SR)
    embs = _embed(audio, wins)
    voices = _voices(embs, threshold or THRESHOLD)
    means, counts = _voice_stats(embs, voices)
    centers = np.array([(s + e) / 2 for s, e in wins])

    word_voice = [int(voices[np.argmin(np.abs(centers - (w["start"] + w["end"]) / 2))]) for w in words]
    group = merge_voices(means, counts, num_speakers)
    return {
        "lines": build_lines(words, [int(group[v]) for v in word_voice]),
        "voices": [{"mean": [round(float(x), 5) for x in m], "count": int(c)} for m, c in zip(means, counts)],
        "words": [{"start": w["start"], "end": w["end"], "word": w["word"], "voice": v, **({"p": w["p"]} if "p" in w else {}), **({"lang": w["lang"]} if w.get("lang") else {})}
                  for w, v in zip(words, word_voice)],
    }


def diarize(audio: np.ndarray, segments: list[dict], num_speakers: int = 0,
            threshold: float | None = None) -> list[dict]:
    """화자별 발화 줄 목록만 돌려준다 (벤치 스크립트 호환용)."""
    return diarize_full(audio, segments, num_speakers, threshold)["lines"]
