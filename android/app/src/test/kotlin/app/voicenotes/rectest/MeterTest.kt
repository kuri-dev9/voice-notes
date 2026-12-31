package app.voicenotes.rectest

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random

/** 가짜 시계로 30분치를 돌려 본다 */
class MeterTest {
    private val rnd = Random(1)
    private val loud = ShortArray(1600) { (rnd.nextInt(2000) - 1000).toShort() }
    private val hush = ShortArray(1600) { (if (it % 7 == 0) 1 else 0).toShort() }
    private val zero = ShortArray(1600)
    private val start = 5_000_000_000L

    /** 0.1초마다 읽는다. late: 그 읽기가 몇 초 늦나, skip: 그 소리가 아예 빠지나, ppm: 마이크 시계의 차이 */
    private fun run(sec: Int, late: (Double) -> Double = { 0.0 }, skip: (Double) -> Boolean = { false }, ppm: Double = 0.0, buf: (Double) -> ShortArray = { loud },
                    tail: Double = 0.0): Meter.Result {
        val m = Meter()
        var now = start
        for (i in 0..sec * 10) {
            val t = i / 10.0
            if (skip(t)) continue
            val due = start + (t * (1 + ppm / 1e6) * 1e9).toLong() + (late(t) * 1e9).toLong() + rnd.nextInt(8_000_000)
            now = maxOf(now, due)
            m.read(now, buf(t), 1600)
        }
        return m.finish(now + (tail * 1e9).toLong())
    }

    @Test fun 멀쩡한_30분() {
        val r = run(1800)
        assertEquals(0.0, r.missing, 0.0)
        assertEquals("30분 0초 중 빠진 소리 0초", summary(r))
        assertEquals(listOf("처음부터 끝까지 소리가 이어졌어요."), reasons(r, 0))
    }

    @Test fun 시계가_조금_달라도_빠진_것이_아니다() {
        for (ppm in listOf(-150.0, -40.0, 40.0, 150.0)) assertEquals("$ppm", 0.0, run(3600, ppm = ppm).missing, 0.0)
    }

    @Test fun 늦게_몰아서_읽은_것은_빠진_것이_아니다() {
        // 600초부터 7초 동안 멈췄다가 쌓인 소리를 한꺼번에 읽는다
        val r = run(1800, late = { t -> if (t in 600.0..607.0) 607.0 - t else 0.0 })
        assertEquals(0.0, r.missing, 0.0)
        assertEquals(1, r.longGaps.size)
        assertTrue(r.maxGap > 6.5)
    }

    @Test fun 처음_읽기가_늦어도() {
        assertEquals(0.0, run(60, late = { t -> if (t < 0.8) 0.8 - t else 0.0 }).missing, 0.0)
    }

    @Test fun 빠진_소리와_그_때를_찾는다() {
        val r = run(1800, skip = { it in 300.0..302.95 || it in 1200.0..1200.45 })
        assertEquals(2, r.lost.size)
        assertEquals(3.5, r.lostSec, 0.06)
        assertEquals(300.0, r.lost[0].at, 4.0)
        assertEquals(1200.0, r.lost[1].at, 4.0)
        assertEquals("30분 0초 중 빠진 소리 3.5초", summary(r))
    }

    @Test fun 조금씩_계속_빠져도_찾는다() {
        val r = run(1800, skip = { ((it * 10).toInt() % 100) == 57 }, buf = { loud })   // 1%
        assertEquals(18.0, r.lostSec, 0.5)
    }

    @Test fun 멎은_채_끝나면_끝부분도_빠진_것() {
        assertEquals(20.0, run(100, tail = 20.0).lostSec, 0.05)
    }

    @Test fun 막힌_0과_조용한_것을_나눈다() {
        val r = run(600, buf = { t -> if (t in 100.0..129.95) zero else if (t in 200.0..299.95) hush else loud })
        assertEquals(1, r.zeros.size)
        assertEquals(30.0, r.zeroSec, 0.05)
        assertEquals(100.0, r.zeros[0].at, 0.3)
        assertEquals(0.0, r.lostSec, 0.0)
        assertTrue("조용한 초 ${r.quiet}", r.quiet in 97..101)
        assertEquals("10분 0초 중 빠진 소리 30초", summary(r))
    }

    @Test fun 끝까지_0이면_모두_막힌_것() {
        assertEquals(60.1, run(60, buf = { zero }).zeroSec, 0.05)
    }

    @Test fun 저장하지_못한_소리도_센다() {
        val m = Meter()
        for (i in 0..100) m.read(start + i * 100_000_000L, loud, 1600)
        m.drop(16000)
        assertEquals(1.0, m.finish(start + 10_000_000_000L).missing, 0.001)
    }

    @Test fun 아무것도_못_받았을_때() {
        assertEquals("0초 중 빠진 소리 0초", summary(Meter().finish(start)))
    }

    @Test fun 글자() {
        assertEquals("0.1초 미만", fmtLost(0.06))
        assertEquals("1분 5초", fmtLost(65.4))
        assertEquals("1:02:03", fmtClock(3723.0))
    }

    @Test fun wav_머리() {
        val h = wavHead(32000)
        assertEquals(44, h.size)
        assertArrayEquals("RIFF".toByteArray(), h.copyOfRange(0, 4))
        assertArrayEquals(byteArrayOf(0x24, 0x7D, 0, 0), h.copyOfRange(4, 8))
        assertArrayEquals(byteArrayOf(0x80.toByte(), 0x3E, 0, 0), h.copyOfRange(24, 28))
        assertArrayEquals(byteArrayOf(0, 0x7D, 0, 0), h.copyOfRange(40, 44))
    }

    @Test fun 소리_크기() {
        val m = Meter()
        assertEquals(null, m.levels())
        fun put(v: Int, sec: Int) = repeat(sec * 10) { m.read(start + m.frames * 62_500, ShortArray(1600) { (if (it % 2 == 0) v else -v).toShort() }, 1600) }
        put(0, 5); put(52, 10); put(3277, 2)           // 0뿐인 초는 세지 않는다. 52 = -56dBFS, 3277 = -20dBFS
        assertEquals(listOf(-56, -56, -20), m.levels())
        assertEquals(listOf(0, 0, 28, 100, 100), listOf(0.0, 5.0, 52.0, 3300.0, 30000.0).map(::bar))
    }
}
