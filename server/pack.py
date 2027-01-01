"""휴대폰 앱이 소리를 그대로 두고 줄여 보낸 덩이를 푼다. 형식은 앱의 Pack.kt가 기준이다.

한 덩이: 시작 위치 u32 · 샘플 수 u16 (little-endian) · 차수 u8 · 그다음
 - 차수 0~3: 묶음(320샘플)마다 k u8 · 모든 샘플의 낮은 k비트 · (바이트 맞춤) · 모든 샘플의 나머지를 그 수만큼의 0과 1 하나로 · (바이트 맞춤)
   값은 앞 샘플과의 차이를 차수만큼 되풀이한 것(16비트로 넘치면 그대로 돈다)을 0, -1, 1, -2, 2 … → 0, 1, 2, 3, 4 …로 바꾼 것. 비트는 높은 자리부터
 - 차수 255: PCM 그대로
"""
import numpy as np

BLOCK = 320
HEAD = 7


def unpack(data: bytes) -> tuple[int, bytes]:
    """(시작 샘플 u32, PCM 16비트 little-endian). 형식에 조금이라도 어긋나면 ValueError"""
    if len(data) < HEAD:
        raise ValueError("머리가 모자람")
    start, n, order = int.from_bytes(data[:4], "little"), int.from_bytes(data[4:6], "little"), data[6]
    full = HEAD + 2 * n
    if order == 255 and n and len(data) == full:
        return start, bytes(data[HEAD:])
    blocks = (n + BLOCK - 1) // BLOCK
    # 줄인 덩이는 늘 PCM보다 작다 (작지 않으면 앱이 255로 보낸다). 큰 덩이를 풀다 메모리를 쓰지 않게도 한다
    if not n or order > 3 or not HEAD + blocks <= len(data) < full:
        raise ValueError(f"샘플 수, 차수, 길이가 맞지 않음 ({n}, {order}, {len(data)})")
    raw = np.frombuffer(data, np.uint8)
    ks = raw[HEAD:HEAD + blocks]
    if ks.max() > 15:
        raise ValueError(f"k가 {ks.max()}")
    k = np.repeat(ks, BLOCK)[:n].astype(np.int64)
    end = np.cumsum(k)
    cut = HEAD + blocks + (int(end[-1]) + 7) // 8
    if cut >= len(data):
        raise ValueError("낮은 비트나 나머지가 모자람")
    low, at, v = np.unpackbits(raw[HEAD + blocks:cut]), end - k, np.zeros(n, np.int64)
    for j in range(int(ks.max())):      # 샘플이 아니라 비트 자리마다 한 번 (많아야 15번)
        m = k > j
        v[m] = v[m] << 1 | low[at[m] + j]
    ones = np.flatnonzero(np.unpackbits(raw[cut:]))
    if len(ones) != n or int(ones[-1]) // 8 != len(data) - cut - 1 or low[int(end[-1]):].any():
        raise ValueError("나머지의 수가 다르거나 남는 바이트가 있음")
    v |= np.diff(ones, prepend=-1) - 1 << k
    if v.max() > 0xFFFF:
        raise ValueError("16비트를 넘음")
    x = ((v >> 1) ^ -(v & 1)).astype(np.uint16)
    for _ in range(order):
        x = np.cumsum(x, dtype=np.uint16)
    return start, x.astype("<u2").tobytes()
