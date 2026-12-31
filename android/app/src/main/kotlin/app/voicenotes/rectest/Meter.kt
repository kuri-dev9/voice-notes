package app.voicenotes.rectest

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Locale
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.sqrt

const val RATE = 16000

/**
 * 빠진 소리를 잰다 (Android 없이 단위 시험을 할 수 있게 숫자만 다룬다).
 *
 * 밀림 = 지난 시간 - 받은 소리의 길이. 읽기가 늦었을 뿐이면 밀린 소리를 곧 몰아서 받아 밀림이 제자리로 돌아오고, 소리가 정말 빠졌으면
 * 돌아오지 않는다. 그래서 2초마다 가장 작은 밀림을 적어 두고, 그 뒤로 다시 내려오지 않은 만큼만 빠진 것으로 센다.
 * 마이크와 휴대폰의 시계는 조금 다르게 가므로(백만분의 수십) 아주 천천히 벌어지는 것은 허용치까지 뺀다.
 */
class Meter(private val rate: Int = RATE) {
    class Span(val at: Double, val sec: Double)
    class Result(val total: Double, val lost: List<Span>, val slow: Double, val zeros: List<Span>, val dropped: Double, val quiet: Int, val lag: Double,
                 val longGaps: List<Span>, val maxGap: Double) {
        val lostSec get() = lost.sumOf { it.sec } + slow + dropped
        val zeroSec get() = zeros.sumOf { it.sec }
        val missing get() = lostSec + zeroSec
    }

    var frames = 0L; private set          // 받은 전체
    var rms = 0.0; private set            // 방금 받은 소리의 크기
    val zeroNow get() = zeroRun.toDouble() / rate
    private var counted = 0L              // 첫 읽기 뒤에 받은 것
    private var t0 = 0L
    private var last = 0L
    private val mins = ArrayList<Double>()   // 2초 칸마다 가장 작은 밀림
    private val slots = ArrayList<Long>()
    private var zeroRun = 0L
    private val zeros = ArrayList<Span>()
    private val gaps = ArrayList<Span>()
    private var maxGap = 0.0
    private var dropped = 0L
    private var secSum = 0.0
    private var secN = 0
    private var secLoud = false
    private var quiet = 0
    private val secs = ArrayList<Double>()   // 1초마다 소리 크기 (dBFS). 정확히 0뿐인 초는 빼고

    /** 1초 크기의 작은 쪽 10%, 중간값, 큰 쪽 10% (dBFS) */
    fun levels(): List<Int>? = if (secs.isEmpty()) null else secs.sorted().let { s -> listOf(.1, .5, .9).map { Math.round(s[(it * (s.size - 1)).toInt()]).toInt() } }

    fun sec(now: Long) = if (t0 == 0L) 0.0 else (now - t0) / 1e9

    /** now: 읽기가 끝난 때(elapsedRealtimeNanos) */
    fun read(now: Long, buf: ShortArray, n: Int) {
        if (n <= 0) return
        if (t0 == 0L) t0 = now else {
            counted += n
            val gap = (now - last) / 1e9
            maxGap = max(maxGap, gap)
            if (gap >= LONG_GAP) gaps.add(Span(sec(last), gap))
        }
        last = now
        frames += n
        val lag = sec(now) - counted.toDouble() / rate
        val slot = (sec(now) / SLOT).toLong()
        if (slots.isEmpty() || slots.last() != slot) { slots.add(slot); mins.add(lag) } else if (lag < mins.last()) mins[mins.size - 1] = lag

        var sum = 0.0
        for (i in 0 until n) {
            val v = buf[i].toInt()
            if (v == 0) zeroRun++ else { if (zeroRun > 0) endZero(sec(now) - (n - i).toDouble() / rate); secLoud = true }
            sum += (v * v).toDouble()
        }
        rms = sqrt(sum / n)
        secSum += sum
        secN += n
        if (secN >= rate) {
            if (secLoud && sqrt(secSum / secN) < QUIET) quiet++   // 조용하지만 0은 아니다: 마이크는 살아 있다
            if (secLoud) secs.add(dbfs(sqrt(secSum / secN)))
            secSum = 0.0; secN = 0; secLoud = false
        }
    }

    /** 저장이 밀려 버린 소리 */
    fun drop(n: Int) { dropped += n }

    private fun endZero(at: Double) {
        val len = zeroRun.toDouble() / rate
        if (len >= ZERO_SEC) zeros.add(Span(max(0.0, at - len), len))
        zeroRun = 0
    }

    /** now: 멈춘 때. 마이크가 그 전에 이미 답을 멈췄으면 그만큼도 빠진 것이다 */
    fun finish(now: Long): Result {
        if (t0 == 0L) return Result(0.0, listOf(), 0.0, listOf(), 0.0, 0, 0.0, listOf(), 0.0)
        if (zeroRun > 0) endZero(sec(last))
        val floor = mins.toDoubleArray()
        for (i in floor.size - 2 downTo 0) floor[i] = minOf(floor[i], floor[i + 1])
        val lost = ArrayList<Span>()
        for (i in 1 until floor.size) if (floor[i] - floor[i - 1] >= STEP) lost.add(Span(slots[i] * SLOT, floor[i] - floor[i - 1]))
        val rest = floor.last() - floor.first() - lost.sumOf { it.sec }
        val slow = if (rest > DRIFT * sec(last) + STEP) rest else 0.0
        val tail = (now - last) / 1e9
        if (tail >= LONG_GAP) lost.add(Span(sec(last), tail))
        return Result(max(sec(now), 0.0), lost, slow, zeros.toList(), dropped.toDouble() / rate, quiet, floor.last() - floor.first(), gaps.toList(), max(maxGap, tail))
    }

    companion object {
        const val SLOT = 2.0        // 초
        const val STEP = 0.05       // 한 번에 이만큼 넘게 벌어지면 빠진 것
        const val DRIFT = 0.0003    // 두 시계의 차이로 봐주는 몫
        const val ZERO_SEC = 1.0    // 정확히 0이 이만큼 이어지면 막힌 것 (조용한 방에도 잡음이 있어 0은 아니다)
        const val LONG_GAP = 0.5    // 읽기 사이가 이보다 길면 적어 둔다
        const val QUIET = 33.0      // 약 -60dBFS
    }
}

fun dbfs(rms: Double) = 20 * log10(max(rms, 0.3) / 32768)
/** 소리 막대 (0~100). 노트북 화면과 같은 눈금: -70dB → 0, -20dB → 가득 */
fun bar(rms: Double) = ((dbfs(rms) + 70) * 2).toInt().coerceIn(0, 100)

fun fmtMin(sec: Double): String { val s = Math.round(sec); return if (s < 60) "${s}초" else "${s / 60}분 ${s % 60}초" }
fun fmtClock(sec: Double): String {
    val s = sec.toLong()
    return if (s < 3600) String.format(Locale.US, "%d:%02d", s / 60, s % 60) else String.format(Locale.US, "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60)
}
fun fmtLost(sec: Double) = when {
    sec < 0.005 -> "0초"
    sec < 0.1 -> "0.1초 미만"
    sec < 10 -> String.format(Locale.US, "%.1f초", sec)
    else -> fmtMin(sec)
}
fun summary(r: Meter.Result) = "${fmtMin(r.total)} 중 빠진 소리 ${fmtLost(r.missing)}"

/** 왜 빠졌는지 쉬운 말로 */
fun reasons(r: Meter.Result, silenced: Int): List<String> = buildList {
    if (r.missing < 0.005) add("처음부터 끝까지 소리가 이어졌어요.")
    if (r.lostSec >= 0.005) add("녹음되지 않은 소리 ${fmtLost(r.lostSec)}" + r.lost.take(3).joinToString("") { " · ${fmtClock(it.at)}쯤 ${fmtLost(it.sec)}" } + if (r.lost.size > 3) " 등" else "")
    if (r.zeros.isNotEmpty()) add("소리가 막혀 0만 들어온 곳 ${fmtLost(r.zeroSec)}" + r.zeros.take(3).joinToString("") { " · ${fmtClock(it.at)}쯤 ${fmtLost(it.sec)}" } + if (r.zeros.size > 3) " 등" else "")
    if (silenced > 0) add("전화나 다른 앱이 마이크를 가져간 적이 ${silenced}번 있어요.")
    if (r.quiet > r.total * 0.9 && r.total > 10) add("소리는 이어졌지만 거의 조용했어요. TV나 음악을 틀고 하면 귀로도 확인할 수 있어요.")
}

const val WAV_HEAD = 44
/** 16kHz 모노 16bit WAV의 머리 44바이트 */
fun wavHead(data: Long, rate: Int = RATE): ByteArray = ByteBuffer.allocate(WAV_HEAD).order(ByteOrder.LITTLE_ENDIAN).apply {
    put("RIFF".toByteArray()); putInt((data + 36).coerceAtMost(0xFFFFFFFFL).toInt()); put("WAVEfmt ".toByteArray()); putInt(16)
    putShort(1); putShort(1); putInt(rate); putInt(rate * 2); putShort(2); putShort(16)
    put("data".toByteArray()); putInt(data.coerceAtMost(0xFFFFFFFFL).toInt())
}.array()
