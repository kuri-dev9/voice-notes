"""화자 분리 방식 비교: 같은 Whisper 단어 시각(diar_cache.py 결과)에 화자 특징 모델·묶는 방식만 바꿔 정확도를 잰다.

방식
- ecapa / campp / wespk: 지금 정밀 처리와 같은 창(2초, 1초 간격)에서 화자 특징을 뽑아 묶는다
  - 자동: 지금처럼 거리 기준으로 목소리 묶음을 만든다 (기준값은 여러 개를 시험해 가장 나은 하나를 고른다)
  - 인원 지정: 정답 인원으로 묶는다
- seg+campp / seg+wespk: sherpa-onnx OfflineSpeakerDiarization (pyannote 분할 + 화자 특징), 단어와 무관하게 구간을 낸다
지표
- 화자 정확도: 결과 화자 ↔ 정답 화자를 겹친 시간이 최대가 되게 1:1로 짝지은 뒤, 겹친 시간 중 맞게 붙은 비율 (eval_diar.py와 같음)
- DER: 10ms 단위. (놓친 말 + 없는 말 + 다른 사람으로 붙인 말) / 정답 말 시간. 겹침 허용 범위(collar) 없음
사용법: worker/.venv/bin/python bench/scripts/diar_compare.py <cache 폴더> <출력 json> <이름=wav=정답json>...
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

import numpy as np
import sherpa_onnx
import soundfile as sf
from sklearn.cluster import AgglomerativeClustering

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker import diarize as dz  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))

M = Path("data/worker/models")
SPK = M / "spk"
MODELS = {"campp": SPK / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
          "wespk": SPK / "wespeaker_en_voxceleb_resnet34_LM.onnx"}
SEG = SPK / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
THRS = [round(x, 2) for x in np.arange(0.30, 0.95, 0.04)]

cache, out = Path(sys.argv[1]), Path(sys.argv[2])
sets = [a.split("=") for a in sys.argv[3:]]


from diar_compare_metrics import der, speaker_accuracy, speaker_hit  # noqa: E402


# ---------- 화자 특징 ----------
_ext = {}


def sherpa_embed(name, audio, wins):
    if name not in _ext:
        _ext[name] = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODELS[name]), num_threads=4))
    ext = _ext[name]
    embs = []
    for s, e in wins:
        st = ext.create_stream()
        st.accept_waveform(dz.SR, audio[int(s * dz.SR):int(e * dz.SR)])
        st.input_finished()
        embs.append(np.array(ext.compute(st)))
    embs = np.stack(embs)
    return embs / np.linalg.norm(embs, axis=1, keepdims=True)


def embed(name, audio, wins):
    if name == "ecapa":
        if dz._encoder is None:
            dz.load_encoder(str(M / "ecapa"))
        return dz._embed(audio, wins)
    return sherpa_embed(name, audio, wins)


def lines_from(words, wins, win_labels):
    centers = np.array([(s + e) / 2 for s, e in wins])
    labels = [int(win_labels[np.argmin(np.abs(centers - (w["start"] + w["end"]) / 2))]) for w in words]
    return dz.build_lines(words, labels)


_sd = {}


def seg_diarize(name, audio, n, thr):
    key = (name, n, thr)
    if key not in _sd:
        cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(SEG))),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODELS[name])),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=n if n else -1, threshold=thr),
            min_duration_on=0.3, min_duration_off=0.5)
        _sd[key] = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    res = _sd[key].process(audio).sort_by_start_time()
    return [{"speaker": r.speaker + 1, "start": r.start, "end": r.end} for r in res]


def words_on_segments(words, segs):
    """pyannote 구간을 단어에 옮겨 줄을 만든다 (겹치는 시간이 가장 긴 구간의 화자, 없으면 가장 가까운 구간)"""
    labels = []
    for w in words:
        best, bo = None, -1.0
        for s in segs:
            ov = min(w["end"], s["end"]) - max(w["start"], s["start"])
            d = ov if ov > 0 else -min(abs(w["start"] - s["end"]), abs(s["start"] - w["end"]))
            if d > bo:
                best, bo = s["speaker"], d
        labels.append(best or 0)
    return dz.build_lines(words, labels)


# ---------- 실행 ----------
rows = []
for name, wav, ref in sets:
    audio, sr = sf.read(wav, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    assert sr == dz.SR
    total = len(audio) / sr
    turns = json.loads(Path(ref).read_text(encoding="utf-8")) if ref else None
    n_ref = len({t["speaker"] for t in turns}) if turns else 0
    d = json.loads((cache / f"{Path(wav).stem}.json").read_text(encoding="utf-8"))
    words = [{"start": w["start"], "end": w["end"], "word": w["word"]} for w in d["words"]]
    wins = dz._windows(dz._speech_regions(words), total)

    def add(system, mode, lines, sec, extra=None):
        row = {"set": name, "system": system, "mode": mode, "spk": len({ln["speaker"] for ln in lines}), "sec": round(sec, 2)}
        if turns:
            row.update(acc=round(speaker_accuracy(lines, turns), 4), hit=round(speaker_hit(lines, turns), 4), der=round(der(lines, turns, total), 4))
        row.update(extra or {})
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)

    # 지금 정밀 처리 결과 그대로 (자동), 정답 인원으로 화자 수 맞추기
    add("현재", "자동", d["lines"], d["timing"].get("diarize", 0) if isinstance(d.get("timing"), dict) else 0,
        {"voices": len(d["voices"])})
    if n_ref:
        add("현재", "인원 지정", dz.regroup(d["voices"], d["words"], n_ref), 0)

    for model in ("ecapa", "campp", "wespk"):
        t0 = time.time()
        embs = embed(model, audio, wins)
        sec = time.time() - t0
        for thr in THRS:
            v = dz._voices(embs, thr)
            add(model, f"자동@{thr}", lines_from(words, wins, v), sec, {"voices": int(v.max() + 1)})
        if n_ref:
            lab = AgglomerativeClustering(n_clusters=min(n_ref, len(embs)), metric="cosine", linkage="average").fit_predict(embs)
            add(model, "인원 지정", lines_from(words, wins, lab), sec)
            v = dz._voices(embs, 0.62 if model == "ecapa" else 0.5)
            add(model, "묶음→인원", lines_from(words, wins, dz.merge_voices(*dz._voice_stats(embs, v), n_ref)[v]), sec)

    # seg+wespk는 첫 세트(conv)에서 느리고(20초) 약해서(인원 지정 72%) 뺐다. 기준값도 0.6·0.8만
    for model in ("campp",):
        for thr in (0.6, 0.8):
            t0 = time.time()
            segs = seg_diarize(model, audio, 0, thr)
            sec = time.time() - t0
            add(f"seg+{model}", f"자동@{thr}", segs, sec, {"on_words": False})
            add(f"seg+{model}", f"자동@{thr}·단어", words_on_segments(words, segs), sec)
        if n_ref:
            t0 = time.time()
            segs = seg_diarize(model, audio, n_ref, 0.5)
            sec = time.time() - t0
            add(f"seg+{model}", "인원 지정", segs, sec)
            add(f"seg+{model}", "인원 지정·단어", words_on_segments(words, segs), sec)

out.write_text(json.dumps(rows, ensure_ascii=False, indent=0), encoding="utf-8")
print("DONE")
