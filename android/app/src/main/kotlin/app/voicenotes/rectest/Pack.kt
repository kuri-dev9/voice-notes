package app.voicenotes.rectest

/**
 * 소리를 한 바이트도 바꾸지 않고 줄인다 (서버의 server/pack.py가 푼다). 조용한 녹음일수록 많이 준다.
 * Opus처럼 소리를 버리는 방법은 작게 들어온 말을 받아쓰기가 놓쳐서 쓰지 않는다.
 *
 * 한 덩이: 시작 위치 u32 · 샘플 수 u16 (둘 다 샘플 단위, little-endian) · 차수 u8 · 그다음
 *  - 차수 0~3: 묶음(320샘플)마다 k u8 · 모든 샘플의 낮은 k비트 · (바이트 맞춤) · 모든 샘플의 나머지를 그 수만큼의 0과 1 하나로 · (바이트 맞춤)
 *    값은 앞 샘플과의 차이를 차수만큼 되풀이한 것(16비트로 넘치면 그대로 돈다)을 0, -1, 1, -2, 2 … → 0, 1, 2, 3, 4 …로 바꾼 것. 비트는 높은 자리부터
 *  - 차수 255: PCM 그대로 (줄지 않는 소리)
 * 덩이마다 따로 풀린다. 끊겨도 서버가 받은 자리부터 다시 만들면 된다.
 */
const val PACK_BLOCK = 320
const val PACK_HEAD = 7

fun pack(pcm: ByteArray, bytes: Int, start: Long): ByteArray {
    val n = bytes / 2
    require(n in 1..65535)
    var x = IntArray(n) { ((pcm[2 * it].toInt() and 255) or (pcm[2 * it + 1].toInt() shl 8)) }
    val blocks = (n + PACK_BLOCK - 1) / PACK_BLOCK
    var best = Long.MAX_VALUE
    var order = 0
    var z = IntArray(0)
    var ks = IntArray(0)
    for (o in 0..3) {
        if (o > 0) { val p = x; x = IntArray(n) { (p[it] - if (it > 0) p[it - 1] else 0).toShort().toInt() } }
        val v = IntArray(n) { ((x[it] shl 1) xor (x[it] shr 31)) and 0xFFFF }
        val k = IntArray(blocks)
        var bits = 0L
        for (b in 0 until blocks) {
            val a = b * PACK_BLOCK
            val e = minOf(n, a + PACK_BLOCK)
            var low = Long.MAX_VALUE
            for (c in 0..15) {
                var s = (e - a) * (c + 1L)
                for (i in a until e) s += v[i] shr c
                if (s < low) { low = s; k[b] = c }
            }
            bits += low
        }
        if (bits < best) { best = bits; order = o; z = v; ks = k }
    }
    var low = 0L
    for (b in 0 until blocks) low += ks[b].toLong() * (minOf(n, (b + 1) * PACK_BLOCK) - b * PACK_BLOCK)
    val size = PACK_HEAD + blocks + (low + 7) / 8 + (best - low + 7) / 8
    val raw = size >= PACK_HEAD + 2 * n
    val out = ByteArray(if (raw) PACK_HEAD + 2 * n else size.toInt())
    for (i in 0..3) out[i] = (start shr (8 * i)).toByte()
    out[4] = n.toByte(); out[5] = (n shr 8).toByte()
    if (raw) { out[6] = -1; System.arraycopy(pcm, 0, out, PACK_HEAD, 2 * n); return out }
    out[6] = order.toByte()
    for (b in 0 until blocks) out[PACK_HEAD + b] = ks[b].toByte()
    var at = (PACK_HEAD + blocks) * 8L
    fun one(p: Long) { val i = (p shr 3).toInt(); out[i] = (out[i].toInt() or (128 shr (p and 7).toInt())).toByte() }
    for (i in 0 until n) for (b in ks[i / PACK_BLOCK] - 1 downTo 0) { if (z[i] shr b and 1 == 1) one(at); at++ }
    at = (at + 7) / 8 * 8
    for (i in 0 until n) { at += z[i] shr ks[i / PACK_BLOCK]; one(at++) }
    return out
}
