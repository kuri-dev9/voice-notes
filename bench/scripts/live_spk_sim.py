"""실시간 화자 표시(server/stream.py OnlineSpeakers + 5초마다 다시 묶기)를 오프라인으로 그대로 흉내 내 원인을 찾는다.

정밀 처리 단어 시각(diar_cache.py 결과)을 0.5초 쉼에서 나눠 실시간과 같은 발화 단위로 만들고, 발화가 끝날 때마다
- 0.8초 이상이면 발화 전체의 화자 특징을 뽑아 가장 가까운 중심에 붙이거나(유사도 ≥ 0.55) 새 화자를 만든다
- 5초마다 지금까지의 발화 특징 전체를 다시 묶는다 (워커 /cluster = diarize._cluster, 거리 기준 0.5, 녹음 전 인원은 상한)
방식(variant)을 바꿔 가며 마지막 화자 수와 화자 정확도를 본다.
사용법: worker/.venv/bin/python bench/scripts/live_spk_sim.py <cache 폴더> <이름=wav=정답json(없으면 비움)=녹음전인원>...
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from sklearn.cluster import AgglomerativeClustering

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker import diarize as dz  # noqa: E402

CHUNK_GAP, MIN_EMBED, SPK_SIM, RECLUSTER_SEC, THR = 0.5, 0.8, 0.55, 5.0, 0.5


class Online:
    def __init__(self, mx, sim):
        self.c, self.n, self.mx, self.sim = [], [], mx, sim

    def assign(self, e):
        if self.c:
            s = [float(c @ e) for c in self.c]
            i = int(np.argmax(s))
            if s[i] >= self.sim or (self.mx and len(self.c) >= self.mx):
                v = self.c[i] * self.n[i] + e
                self.c[i] = v / np.linalg.norm(v)
                self.n[i] = min(self.n[i] + 1, 30)
                return i + 1
        self.c.append(e)
        self.n.append(1)
        return len(self.c)

    def reset(self, cents, counts):
        self.c = [c / np.linalg.norm(c) for c in cents]
        self.n = [min(k, 30) for k in counts]


def cluster_current(embs, n, thr):
    return dz._cluster(embs, n, thr)


def cluster_noabsorb(embs, n, thr):
    """자투리 흡수를 발화가 충분히 쌓였을 때만 (흡수 기준을 발화 수에 맞춰): 발화 20개 미만이면 흡수하지 않는다"""
    if len(embs) < 20:
        lab = AgglomerativeClustering(n_clusters=None, distance_threshold=thr, metric="cosine",
                                      linkage="average").fit_predict(embs) if len(embs) > 1 else np.zeros(1, int)
        lab = np.unique(lab, return_inverse=True)[1]
        return dz.merge_voices(*dz._voice_stats(embs, lab), n)[lab]
    return dz._cluster(embs, n, thr)


def cluster_fixed_n(embs, n, thr):
    """녹음 전에 인원을 골랐으면 그 수로 묶는다 (발화가 인원보다 적으면 발화 수만큼)"""
    if n and len(embs) >= n:
        return AgglomerativeClustering(n_clusters=n, metric="cosine", linkage="average").fit_predict(embs)
    return cluster_noabsorb(embs, 0, thr)


def merge_small(embs, lab, min_size):
    """가장 작은 묶음부터 하나씩 가장 가까운 묶음에 합친다 (한꺼번에 가장 큰 묶음으로 몰지 않게). 묶음이 1개가 되면 멈춘다"""
    lab = np.unique(lab, return_inverse=True)[1]
    while True:
        ids, cnt = np.unique(lab, return_counts=True)
        if len(ids) <= 1 or cnt.min() >= min_size:
            return np.unique(lab, return_inverse=True)[1]
        small = ids[np.argmin(cnt)]
        cent = {i: embs[lab == i].mean(axis=0) for i in ids}
        cs = cent[small] / np.linalg.norm(cent[small])
        others = [i for i in ids if i != small]
        sims = [float(cs @ (cent[i] / np.linalg.norm(cent[i]))) for i in others]
        lab[lab == small] = others[int(np.argmax(sims))]


def cluster_stepwise(embs, n, thr):
    """거리 기준으로 묶은 뒤, 발화 3개 미만(또는 전체의 3% 미만) 묶음을 차례로 가까운 묶음에 합친다. 인원을 알면 그 수로 묶는다"""
    if n and len(embs) >= n:
        return AgglomerativeClustering(n_clusters=n, metric="cosine", linkage="average").fit_predict(embs)
    if len(embs) < 2:
        return np.zeros(len(embs), int)
    lab = AgglomerativeClustering(n_clusters=None, distance_threshold=thr, metric="cosine", linkage="average").fit_predict(embs)
    return merge_small(embs, lab, max(2, int(0.03 * len(embs))) if len(embs) >= 12 else 1)


VARIANTS = {"현재": cluster_current, "자투리흡수 늦게": cluster_noabsorb, "인원 고정": cluster_fixed_n,
            "차례로 합치기+인원 고정": cluster_stepwise}


def run(audio, words, n_hint, clusterer, embed, sim=SPK_SIM, thr=THR):
    utts, cur = [], []
    for w in words:
        if cur and w["start"] - cur[-1]["end"] >= CHUNK_GAP:
            utts.append(cur)
            cur = []
        cur.append(w)
    if cur:
        utts.append(cur)
    on, out, last, last_rc, trace = Online(n_hint, sim), [], None, 0.0, []
    for u in utts:
        s, e = u[0]["start"], u[-1]["end"]
        emb = None
        if e - s >= MIN_EMBED or last is None:
            emb = embed(audio[int(s * dz.SR):int(e * dz.SR)])
            spk = on.assign(emb)
        else:
            spk = last
        out.append({"start": s, "end": e, "emb": emb, "speaker": spk})
        last = spk
        idx = [i for i, x in enumerate(out) if x["emb"] is not None]
        if len(idx) >= 2 and e - last_rc >= RECLUSTER_SEC:
            last_rc = e
            embs = np.stack([out[i]["emb"] for i in idx])
            lab = dict(zip(idx, clusterer(embs, n_hint, thr)))
            order, prev = {}, 1
            for i in idx:
                order.setdefault(lab[i], len(order) + 1)
            for i, x in enumerate(out):
                x["speaker"] = prev = order[lab[i]] if i in lab else prev
            groups = [[out[i]["emb"] for i in idx if order[lab[i]] == k] for k in range(1, len(order) + 1)]
            on.reset([np.mean(g, axis=0) for g in groups], [len(g) for g in groups])
            last = out[-1]["speaker"]
            trace.append((round(e), len(order)))
    return [{"speaker": x["speaker"], "start": x["start"], "end": x["end"]} for x in out], trace


if __name__ == "__main__":
    from diar_compare_metrics import der, speaker_accuracy, speaker_hit  # noqa: E402

    import os
    EMB = os.environ.get("LIVE_EMB", "ecapa")
    THR = float(os.environ.get("LIVE_THR", THR))
    SPK_SIM = float(os.environ.get("LIVE_SIM", SPK_SIM))
    _ext = []

    def _campp():
        if not _ext:
            import sherpa_onnx
            _ext.append(sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model="data/worker/models/spk/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx", num_threads=4)))
        return _ext[0]
    cache = Path(sys.argv[1])
    if dz._encoder is None:
        dz.load_encoder("data/worker/models/ecapa")
    for spec in sys.argv[2:]:
        name, wav, ref, n_hint = spec.split("=")
        audio, _ = sf.read(wav, dtype="float32")
        d = json.loads((cache / f"{Path(wav).stem}.json").read_text(encoding="utf-8"))
        words = d["words"]
        turns = json.loads(Path(ref).read_text(encoding="utf-8")) if ref else None
        emb_cache = {}

        def embed(x):
            k = (len(x), float(x[:50].sum()))
            if k not in emb_cache:
                if EMB == "campp":  # LIVE_EMB=campp: 3D-Speaker CAM++ (sherpa-onnx)
                    st = _campp().create_stream()
                    st.accept_waveform(dz.SR, x if len(x) >= dz.SR else np.pad(x, (0, dz.SR - len(x))))
                    st.input_finished()
                    e = np.array(_campp().compute(st))
                    emb_cache[k] = e / np.linalg.norm(e)
                else:
                    emb_cache[k] = dz.embed_one(x)
            return emb_cache[k]
        for vname, fn in VARIANTS.items():
            for hint in sorted({0, int(n_hint or 0)}):
                lines, trace = run(audio, words, hint, fn, embed, SPK_SIM, THR)
                row = {"set": name, "variant": vname, "녹음전인원": hint, "spk": len({l["speaker"] for l in lines}),
                       "중간 화자 수": [t[1] for t in trace[:: max(1, len(trace) // 8)]]}
                if turns:
                    row.update(acc=round(speaker_accuracy(lines, turns), 4), hit=round(speaker_hit(lines, turns), 4), der=round(der(lines, turns, len(audio) / dz.SR), 4))
                print(json.dumps(row, ensure_ascii=False), flush=True)
