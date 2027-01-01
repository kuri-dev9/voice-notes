package app.voicenotes.rectest

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.sin
import kotlin.random.Random

class PackTest {
    private fun bytes(x: IntArray) = ByteArray(x.size * 2) { (x[it / 2] shr (8 * (it % 2))).toByte() }

    /** 적어 둔 형식대로 따로 푼다 (서버의 것은 bench와 에뮬레이터 시험이 본다) */
    private fun open(p: ByteArray): Pair<Long, ByteArray> {
        fun u(i: Int) = p[i].toInt() and 255
        val start = (0..3).sumOf { u(it).toLong() shl (8 * it) }
        val n = u(4) or (u(5) shl 8)
        if (u(6) == 255) return start to p.copyOfRange(7, p.size)
        var at = (7 + (n + 319) / 320) * 8
        fun bit() = (u(at / 8) shr (7 - at % 8) and 1).also { at++ }
        val x = IntArray(n) { var v = 0; repeat(u(7 + it / 320)) { v = v * 2 + bit() }; v }
        at = (at + 7) / 8 * 8
        for (i in 0 until n) { var q = 0; while (bit() == 0) q++; x[i] = x[i] or (q shl u(7 + i / 320)) }
        assertEquals("남는 바이트가 없다", p.size, (at + 7) / 8)
        for (i in 0 until n) x[i] = (x[i] shr 1) xor -(x[i] and 1)
        repeat(u(6)) { for (i in 1 until n) x[i] = (x[i] + x[i - 1]).toShort().toInt() }
        return start to bytes(x)
    }

    @Test fun 줄였다_풀면_바이트까지_같다() {
        val r = Random(7)
        val kinds = listOf<Pair<String, (Int) -> Int>>(
            "0" to { 0 }, "조용함" to { r.nextInt(-40, 41) }, "말" to { (3000 * sin(it / 9.0) + 900 * sin(it / 2.3)).toInt() + r.nextInt(-30, 31) },
            "잡음" to { r.nextInt(-32768, 32768) }, "끝에서 끝" to { if (it % 2 == 0) 32767 else -32768 }, "한 번 튐" to { if (it == 500) -32768 else 1 })
        for ((name, f) in kinds) for (n in listOf(1, 2, 319, 320, 321, 3200, 8000)) {
            val pcm = bytes(IntArray(n, f))
            val p = pack(pcm, pcm.size, 5_000_000_000L)
            val (at, back) = open(p)
            assertEquals(5_000_000_000L and 0xFFFFFFFFL, at)
            assertArrayEquals("$name $n", pcm, back)
            assertTrue("$name $n: 커지지 않는다", p.size <= pcm.size + PACK_HEAD)
        }
        val quiet = bytes(IntArray(8000) { r.nextInt(-40, 41) })
        assertTrue(pack(quiet, quiet.size, 0).size < quiet.size * 0.5)
    }

    @Test fun 적어_둔_바이트() {   // 서버 시험(bench/scripts/pack_check.py)과 같은 보기
        for ((x, hex) in listOf(intArrayOf(0, 1, -1, 5, 100, -32768) to "020100000600ff00000100ffff050064000080", intArrayOf(0, 1, -1, 5, 100, -98) to "02010000060000050082a40cf02040"))
            assertEquals(hex, pack(bytes(x), 12, 258).joinToString("") { "%02x".format(it) })
    }
}
