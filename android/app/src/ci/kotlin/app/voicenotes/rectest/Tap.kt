package app.voicenotes.rectest

/** 에뮬레이터 시험에서만: 자리마다 다른 잡음을 넣어, 빠지거나 두 번 간 소리가 바이트 비교에서 드러나게 한다 */
object Tap {
    fun mark(b: ShortArray, n: Int, at: Long) {
        for (i in 0 until n) { var x = (at + i) * -0x61c8864680b583ebL; x = x xor (x ushr 29); b[i] = (x * 0x2545F491 ushr 40).toInt().mod(1801).minus(900).toShort() }
    }
}
