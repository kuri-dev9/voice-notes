"""쉼 없이 이어진 긴 발화 안에서 목소리가 바뀌는 곳 찾기 (실시간 번역 녹음).

발화는 0.5초 넘게 쉬어야 끝나서, 여럿이 바로바로 말을 받는 대화에서는 10~26초가 한 사람 말로 묶였다. 짧은 창의 화자 임베딩을
단어 사이마다 앞뒤로 견주어, 뚜렷하게 다를 때만 나눈다. 한 사람 말을 잘게 쪼개는 것보다 덜 나누는 쪽이 낫다.
"""
import numpy as np

MIN_SEC = 2.0    # 나눈 조각은 이보다 짧지 않게 (짧은 맞장구는 나누지 않는다)
NEAR_SEC = 3.0   # 단어 사이의 앞뒤로 이만큼 안에 있는 창만 견준다 (A-B-A에서 B가 A에 묻히지 않게)
SLACK = 0.3      # 창이 견줄 자리를 이만큼 넘어가도 쓴다
CUT_SIM = 0.4    # 앞뒤 목소리가 이보다 덜 닮아야 나눈다 (발화끼리 같은 사람으로 보는 기준은 0.55)


def _mean(wins: np.ndarray, embs: np.ndarray, a: float, b: float) -> np.ndarray | None:
    """[a, b] 안에 든 창의 평균 목소리. 창이 둘보다 적으면 믿기 어려워 None"""
    m = embs[(wins[:, 0] >= a - SLACK) & (wins[:, 1] <= b + SLACK)]
    if len(m) < 2:
        return None
    v = m.mean(axis=0)
    return v / max(float(np.linalg.norm(v)), 1e-9)


def _sim(wins, embs, a: float, t: float, b: float) -> float:
    x, y = _mean(wins, embs, a, t), _mean(wins, embs, t, b)
    return 1.0 if x is None or y is None else float(x @ y)


def find_cuts(words: list[dict], wins, embs) -> list[int]:
    """나눌 자리: 새 조각이 시작되는 단어 번호들. wins·embs: 창의 (시작, 끝)과 임베딩, 시각은 words와 같은 기준"""
    wins, embs = np.asarray(wins, dtype=float), np.asarray(embs, dtype=float)
    lo, hi = words[0]["start"], words[-1]["end"]
    cand = []
    for i in range(1, len(words)):
        a, b = words[i - 1]["end"], words[i]["start"]
        t = (a + b) / 2
        if t - lo < MIN_SEC or hi - t < MIN_SEC:
            continue
        sim = _sim(wins, embs, max(lo, t - NEAR_SEC), t, min(hi, t + NEAR_SEC))
        if sim < CUT_SIM:
            # 바뀐 자리 둘레는 값이 비슷비슷하다: 쉼이 있는 단어 사이를 조금 더 친다
            cand.append((sim - 0.3 * min(max(b - a, 0.0), 0.3), i, t))
    cuts: list[tuple[int, float]] = []
    for _, i, t in sorted(cand):
        if all(abs(t - x) >= MIN_SEC for _, x in cuts):
            cuts.append((i, t))
    cuts.sort()
    # 나눈 조각 전체끼리 다시 견주어, 뚜렷하게 다르지 않은 이웃은 도로 합친다
    while cuts:
        edge = [lo, *(t for _, t in cuts), hi]
        sims = [_sim(wins, embs, edge[k], edge[k + 1], edge[k + 2]) for k in range(len(cuts))]
        k = int(np.argmax(sims))
        if sims[k] < CUT_SIM:
            break
        cuts.pop(k)
    return [i for i, _ in cuts]
