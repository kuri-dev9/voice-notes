package app.voicenotes.rectest

import android.Manifest
import android.annotation.SuppressLint
import android.app.ActivityManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.net.ConnectivityManager
import android.net.Network
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioRecordingConfiguration
import android.media.AudioTimestamp
import android.media.MediaRecorder
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

enum class State { IDLE, REC, SAVING, SENDING }

/** 화면이 보는 지금 상태 */
object Live {
    @Volatile var state = State.IDLE
    @Volatile var since = 0L            // elapsedRealtime
    @Volatile var rms = 0.0
    @Volatile var zero = 0.0            // 0만 이어진 시간(초)
    @Volatile var silenced = false
    @Volatile var quiet = false         // 노트북이 말소리가 작다고 알림
    @Volatile var otherMic = false      // 시험용: 다른 마이크 방식. 저장하지 않아 앱을 다시 켜면 기본으로 돌아온다
    @Volatile var notice: String? = null
    @Volatile var link = Link.OFF
    @Volatile var server: String? = null       // 노트북이 알린 말
    @Volatile var lines = listOf<Line>()
    @Volatile var open = ""
    @Volatile var draft = ""                // 말하는 중인 글의 임시 번역
    @Volatile var marks = 0                 // 중요 표시한 곳
    @Volatile var progress = -1                 // 파일로 올리는 중이면 %
}

class RecService : Service() {
    private val ui = Handler(Looper.getMainLooper())
    private val store by lazy { Store(this) }
    private val pm by lazy { getSystemService(PowerManager::class.java) }
    private var wake: PowerManager.WakeLock? = null
    private var worker: Thread? = null
    @Volatile private var rec: AudioRecord? = null
    @Volatile private var stopAt = 0L                 // elapsedRealtimeNanos. 0이면 녹음 중
    @Volatile private var stopWhy = ""
    private var begin = 0L
    private val silences = AtomicInteger()
    private var offSince = 0L
    private var offTotal = 0L
    private var listening = false
    private val net by lazy { Net(this) }
    @Volatile private var sender: Sender? = null
    @Volatile private var job: Job? = null
    @Volatile private var quit = false
    private var network: Network? = null

    override fun onBind(i: Intent?): IBinder? = null

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        when (i?.action) {
            START -> if (Live.state == State.IDLE && worker == null) begin(State.REC) { record(i.getStringExtra("mode") ?: "notes", i.getStringExtra("langs") ?: "ko") }
            SEND -> if (Live.state == State.IDLE && worker == null) begin(State.SENDING) { sendRest() }
            UPLOAD -> if (Live.state == State.IDLE && worker == null) begin(State.SENDING) { upload() }
            MODE -> change(i.getStringExtra("mode")!!, i.getStringExtra("langs")!!)
            MARK -> mark()
            LATER -> { quit = true; if (Live.state == State.SENDING) sender?.giveUp() }
            WAKE -> sender?.ring()
            STOP -> if (Live.state == State.REC && worker != null) end("[중지]를 눌렀음") else if (worker == null) stopSelf()
            else -> if (worker == null) stopSelf()
        }
        return START_NOT_STICKY      // 마이크 서비스는 뒤에서 저절로 다시 시작할 수 없다. 끊기면 다음에 열 때 알린다
    }

    private fun begin(first: State, work: () -> Unit) {
        begin = SystemClock.elapsedRealtime()
        Live.since = begin; Live.notice = null; Live.zero = 0.0; Live.rms = 0.0; Live.silenced = false; Live.quiet = false
        if (first == State.REC) Live.lines = listOf()       // 남은 소리를 보낼 때는 보던 글을 둔다
        Live.open = ""; Live.draft = ""; Live.server = null; Live.marks = 0; Live.progress = -1; Live.link = Link.OFF
        quit = false; stopAt = 0; stopWhy = ""; silences.set(0); offSince = 0; offTotal = 0; opened = 0; sender = null; job = null; shownMode = "notes"
        try {
            Live.state = first
            dropUpdate(this)
            val n = note()
            if (Build.VERSION.SDK_INT >= 30) startForeground(NOTE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE) else startForeground(NOTE, n)
        } catch (e: Exception) {
            Log.e(TAG, "서비스를 시작하지 못함", e)
            Live.state = State.IDLE
            Live.notice = "시작하지 못했어요 (${e.javaClass.simpleName}). 앱 화면을 연 채로 다시 눌러 주세요."
            stopSelf()
            return
        }
        try { getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(online) } catch (e: Exception) { Log.w(TAG, "네트워크 상태를 못 봄", e) }
        @SuppressLint("WakelockTimeout")   // 녹음이 끝나면 clean()에서 반드시 푼다
        wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "VoiceNotesTest:rec").apply { setReferenceCounted(false); acquire() }
        worker = thread(name = "rec") { try { work() } catch (e: Throwable) { Log.e(TAG, "녹음 오류", e); Live.notice = e.message ?: e.javaClass.simpleName } finally { ui.post { clean() } } }
    }

    private fun end(why: String) {
        if (stopAt != 0L) return
        stopWhy = why
        stopAt = SystemClock.elapsedRealtimeNanos()
        Live.state = State.SAVING
        thread { try { rec?.stop() } catch (_: Exception) { } }     // 막혀 있는 read를 풀어 준다
    }

    private fun clean() {
        unlisten()
        try { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(online) } catch (_: Exception) { }
        network = null
        wake?.let { if (it.isHeld) it.release() }
        wake = null
        worker = null
        Live.state = State.IDLE
        stopForeground(STOP_FOREGROUND_REMOVE)
        Live.notice?.let { warn(it) }
        stopSelf()
    }

    override fun onTaskRemoved(i: Intent?) { log("최근 앱에서 밀어냄 (녹음은 이어짐)") }

    override fun onDestroy() {
        sender?.giveUp()
        if (worker != null) { log("시스템이 서비스를 끝냄"); end("시스템이 서비스를 끝냄"); worker?.join(3000) }
        wake?.let { if (it.isHeld) it.release() }
        unlisten()
        super.onDestroy()
    }

    // ---------- 녹음: 읽는 스레드와 쓰는 스레드를 나눈다 ----------
    @SuppressLint("MissingPermission")
    private fun open(): AudioRecord {
        // VOICE_RECOGNITION: 휴대폰이 소리를 다듬지 않아 받아쓰기에 맞지만 작게 들어오는 기기가 있다. MIC와의 차이는 실제 휴대폰에서 재어 본다
        val mic = if (other) MediaRecorder.AudioSource.MIC else MediaRecorder.AudioSource.VOICE_RECOGNITION
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val r = AudioRecord.Builder().setAudioSource(mic)
            .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE).setChannelMask(AudioFormat.CHANNEL_IN_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setBufferSizeInBytes(maxOf(min, RATE * 2 * 4)).build()      // 읽기가 4초까지 늦어도 견딘다
        rec = r
        r.registerAudioRecordingCallback(mainExecutor, silent)
        r.startRecording()
        if (r.recordingState != AudioRecord.RECORDSTATE_RECORDING) { r.release(); error("마이크를 켜지 못했어요. 다른 앱이 쓰고 있는지 봐 주세요.") }
        return r
    }

    @Volatile private var opened = 0L      // 막혔던 마이크가 풀린 때
    private val silent = object : AudioManager.AudioRecordingCallback() {
        override fun onRecordingConfigChanged(c: List<AudioRecordingConfiguration>) {
            val s = c.any { it.clientAudioSessionId == rec?.audioSessionId && it.isClientSilenced }
            if (s == Live.silenced) return
            Live.silenced = s
            if (s) silences.incrementAndGet() else opened = SystemClock.elapsedRealtime()
            log(if (s) "마이크가 막힘 (전화나 다른 앱)" else "마이크가 다시 열림")
        }
    }

    private var other = false      // 이 녹음의 마이크 방식 (중간에 다시 열어도 같게)

    private fun record(mode: String, langs: String) {
        other = Live.otherMic
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        if (store.free() < NEED) error("저장 공간이 모자라요. 100MB 넘게 비운 뒤 다시 해 주세요.")
        var r = open()
        store.recover(true)       // 끊긴 녹음을 아직 못 살렸으면 새 파일을 만들기 전에 살린다
        val (made, out) = try {
            val x = store.create()
            x to (try { WavOut(contentResolver.openFileDescriptor(x.first, "rw")!!) } catch (e: Exception) { store.discard(x.first); throw e })
        } catch (e: Exception) { r.release(); throw e }
        ui.post { if (stopAt == 0L) listen() }
        shownMode = mode
        val j = Job(made.first.toString(), made.second, mode, langs).apply { one = store.one }
        job = j
        store.job = j
        val pcm = PcmIn(out.copy)
        val closed = java.util.concurrent.atomic.AtomicBoolean()
        val s = Sender(net, j, pcm::read, { out.data }, closed::get, { store.job = j }, { store.calm }, ::linked, ::log)
        sender = s
        val sending = thread(name = "send") { try { s.run() } catch (e: Throwable) { Log.e(TAG, "보내기 오류", e); log("보내기 오류 ${e.javaClass.simpleName}") } }
        val battery0 = battery()
        val setting = setting()
        log("녹음 시작 · 배터리 ${battery0}% · ${heat()} · $setting")

        val q = LinkedBlockingQueue<ShortArray>(600)      // 1분까지 쓰기가 밀려도 버틴다
        val eof = ShortArray(0)
        val writer = thread(name = "write") {
            var next = 0L
            var bad = false
            while (true) {
                val b = q.poll(1, TimeUnit.SECONDS) ?: continue
                if (b === eof) break
                if (bad) continue
                try {
                    out.write(b)
                    val t = SystemClock.elapsedRealtime()
                    if (t >= next) {
                        next = t + 5000
                        out.mark()
                        if (store.free() < STOP_AT) { Live.notice = "저장 공간이 거의 차서 녹음을 멈췄어요. 그때까지의 소리는 저장했어요."; end("저장 공간이 모자람") }
                    }
                } catch (e: Exception) {
                    bad = true
                    Log.e(TAG, "쓰기 오류", e)
                    Live.notice = "소리를 저장하지 못해 녹음을 멈췄어요. 저장 공간을 확인해 주세요."
                    end("저장 오류 ${e.javaClass.simpleName}")
                }
            }
        }

        val m = Meter()
        var first = 0L
        var reopened = 0
        var ts = AudioTimestamp()
        var ts0: AudioTimestamp? = null
        var tsGot = 0L
        var stamp = begin + 3_000
        var note = begin + 300_000
        while (stopAt == 0L) {
            val b = ShortArray(CHUNK)
            val n = r.read(b, 0, CHUNK)
            val now = SystemClock.elapsedRealtimeNanos()
            if (n > 0) {
                if (first == 0L) first = now
                m.read(now, b, n)
                Tap.mark(b, n, m.frames - n)
                Live.rms = m.rms; Live.zero = m.zeroNow
                if (!q.offer(if (n == CHUNK) b else b.copyOf(n))) m.drop(n)
                val t = now / 1_000_000
                // 통화가 끝났는데도 0만 들어오면 마이크를 새로 연다 (한 번 막힐 때마다 한 번)
                if (opened > 0 && !Live.silenced && t - opened > 4000) {
                    if (m.zeroNow > 3) { log("막힘이 풀렸는데 소리가 없어 마이크를 다시 엶"); r.release(); r = open(); ts0 = null }
                    opened = 0
                }
                if (t >= stamp) {
                    stamp = t + 10_000
                    val x = AudioTimestamp()
                    if (r.getTimestamp(x, AudioTimestamp.TIMEBASE_BOOTTIME) == AudioRecord.SUCCESS) {
                        if (ts0 == null) { ts0 = x; tsGot = m.frames }
                        ts = x
                    }
                }
                if (t >= note) {
                    note += 300_000
                    log("배터리 ${battery()}% · ${heat()}")
                }
            } else if (stopAt == 0L) {      // 마이크가 끊김: 다시 연다. 그동안 빠진 만큼은 시간 차이로 잡힌다
                log("마이크 읽기 오류 $n")
                try { r.release() } catch (_: Exception) { }
                if (++reopened > 20) { Live.notice = "마이크가 계속 끊겨 녹음을 멈췄어요. 그때까지의 소리는 저장했어요."; end("마이크 오류"); break }
                SystemClock.sleep(500)
                try { r = open(); ts0 = null; log("마이크를 다시 엶") } catch (e: Exception) { log("다시 열지 못함 ${e.javaClass.simpleName}") }
            }
        }
        val res = m.finish(stopAt)
        try { r.unregisterAudioRecordingCallback(silent) } catch (_: Exception) { }
        try { r.release() } catch (_: Exception) { }
        rec = null
        while (writer.isAlive && !q.offer(eof, 1, TimeUnit.SECONDS)) { /* 쓰기가 밀렸으면 기다린다 */ }
        writer.join()
        try { out.close() } catch (e: Exception) { Log.e(TAG, "닫기 오류", e) }

        j.size = out.data
        store.job = j
        closed.set(true)
        s.ring()
        if (out.data == 0L) {
            s.giveUp(); sending.join(); pcm.close(); store.job = null
            store.discard(made.first)
            if (Live.notice == null) Live.notice = "마이크에서 소리를 하나도 받지 못했어요."
            return
        }
        log("녹음 끝 ($stopWhy) · 배터리 ${battery()}% · ${heat()}")
        store.publish(made.first)
        val off = (offTotal + if (offSince > 0) SystemClock.elapsedRealtime() - offSince else 0) / 1000.0
        val sum = summary(res)
        val why = (reasons(res, silences.get()) + "화면이 꺼져 있던 시간 ${fmtMin(off)} · 배터리 ${battery0}% → ${battery()}%").joinToString("\n")
        val dev = ts0?.let { a -> if (ts.nanoTime > a.nanoTime) (ts.framePosition - a.framePosition).toDouble() / RATE to (ts.nanoTime - a.nanoTime) / 1e9 else null }
        val text = buildString {
            appendLine(sum); appendLine(why); appendLine()
            appendLine("[잰 값]")
            appendLine("걸린 시간 ${f(res.total)}초 · 받은 소리 ${f(m.frames.toDouble() / RATE)}초 (${m.frames}프레임) · 저장한 소리 ${f(out.data / 2.0 / RATE)}초")
            appendLine("녹음 단추에서 첫 소리까지 ${f((first / 1e6 - begin) / 1000)}초")
            appendLine("녹음되지 않은 소리 ${f(res.lostSec)}초 (${res.lost.size}곳, 조금씩 모인 것 ${f(res.slow)}초, 저장이 밀려 버린 것 ${f(res.dropped)}초)")
            appendLine("정확히 0만 이어진 소리 ${f(res.zeroSec)}초 (${res.zeros.size}곳) · 0은 아니지만 아주 조용한 시간 ${res.quiet}초")
            appendLine("시계 차이 ${f(res.lag)}초 · 읽기 사이 가장 긴 간격 ${f(res.maxGap)}초 · 0.5초 넘은 간격 ${res.longGaps.size}번")
            appendLine(if (dev == null) "마이크 시각표(getTimestamp): 얻지 못함" else "마이크 시각표(getTimestamp): ${f(dev.second)}초 동안 ${f(dev.first)}초 (첫 표 때 받은 프레임 $tsGot, 첫 표 위치 ${ts0.framePosition})")
            appendLine("마이크 방식 ${if (other) "MIC(시험용)" else "VOICE_RECOGNITION(기본)"} · 1초 소리 크기 " + (m.levels()?.let { (a, b, c) -> "중간값 ${b}dBFS (작은 쪽 10% $a, 큰 쪽 10% $c)" } ?: "없음"))
            appendLine("마이크가 막힌 횟수 ${silences.get()} · 마이크를 다시 연 횟수 $reopened")
            for ((k, v) in listOf("빠진 곳" to res.lost, "0만 들어온 곳" to res.zeros, "늦게 읽은 곳" to res.longGaps))
                if (v.isNotEmpty()) appendLine("$k: " + v.take(50).joinToString(", ") { "${fmtClock(it.at)}(${f(it.sec)}초)" } + if (v.size > 50) " 외 ${v.size - 50}곳" else "")
            appendLine(); appendLine("[휴대폰]")
            appendLine("${Build.MANUFACTURER} ${Build.MODEL} · Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}) · 앱 ${packageManager.getPackageInfo(packageName, 0).versionName}")
            appendLine("시작할 때: $setting"); appendLine("끝날 때: ${setting()}")
            appendLine(); appendLine("[있었던 일]"); append(store.eventsText())
        }
        store.done(made.first, made.second, sum, why, text)
        Log.i(TAG, "끝: $sum")
        sent(s, sending, j, pcm)
    }

    /** 녹음은 저장됐다. 남은 소리를 마저 보내고 결과를 적는다 */
    private fun sent(s: Sender, t: Thread, j: Job, pcm: PcmIn) {
        if (t.isAlive) { Live.state = State.SENDING; renote() }
        t.join()
        pcm.close()
        sender = null
        if (net.origin == null && j.recId == null) return
        store.append("\n[노트북으로 보내기]\n" + when (j.state) { "DONE" -> "모두 보냄"; "GONE" -> "앞부분만 보냄"; "UNSENT" -> "보내지 못함"; else -> "보내다 멈춤" } +
            " · 노트북이 받은 소리 ${f(j.acked / 2.0 / RATE)}초 / ${f(j.size / 2.0 / RATE)}초 · 끊긴 횟수 ${s.cuts}" + (if (s.raw > 0) " · 보낸 데이터 ${fmtSize(s.wire)} (압축하지 않은 소리의 ${s.wire * 100 / s.raw}%)" else "") + (if (s.odd > 0) " · 이상한 답 ${s.odd}" else "") + "\n")
        Log.i(TAG, "보내기: ${j.state}")
        if (j.state == "DONE") clear(j)
    }

    /** 앱이 꺼졌거나 미뤄 둔 녹음의 나머지 */
    private fun sendRest() {
        val j = store.job ?: return
        val (fd, n) = store.open(j.uri) ?: run { Live.notice = "휴대폰에 저장된 소리 파일을 찾지 못했어요."; store.job = null; return }
        val pcm = PcmIn(fd)
        j.size = n
        job = j
        val s = Sender(net, j, pcm::read, { n }, { true }, { store.job = j }, { store.calm }, ::linked, ::log)
        sender = s
        sent(s, thread(name = "send") { s.run() }, j, pcm)
    }

    /** 다 보냈다: 노트북에 저장된 것을 확인하고 휴대폰의 소리를 지운다. 지금 확인하지 못하면 앱 화면이 이어서 한다 */
    private fun clear(j: Job) {
        store.check(j)
        for (i in 0 until 5) { if (quit) return; tidy(store, net); if (store.clears().isEmpty()) return; Thread.sleep(1000) }
    }

    private fun upload() {
        val j = store.job ?: return
        val fd = store.open(j.uri)?.first ?: run { Live.notice = "휴대폰에 저장된 소리 파일을 찾지 못했어요."; store.job = null; return }
        val ch = java.io.FileInputStream(fd.fileDescriptor).channel
        Live.progress = 0
        val ok = fd.use { uploadAll(net, j, { at, b -> ch.read(java.nio.ByteBuffer.wrap(b), at) }, it.statSize, { quit }, { store.job = j }) { p -> Live.progress = p } }
        Live.progress = -1
        if (ok) { j.state = "DONE"; store.job = j; store.append("\n[노트북으로 보내기]\n전체 소리를 파일로 올림\n"); clear(j) }
        else if (!quit) Live.notice = "다 올리지 못했어요. 연결을 확인하고 다시 눌러 주세요. 올린 데부터 이어서 올려요."
    }

    private fun change(mode: String, langs: String) {
        val j = job ?: return
        if (Live.state != State.REC) return
        val at = (SystemClock.elapsedRealtime() - begin) / 1000.0
        sender?.change(mode, langs, at)
        // 아직 붙기 전이면 처음 화면 그대로 시작하고, 붙은 뒤 그 자리부터 바꾼다
        log(if (mode == "translate") "번역으로 바꿈" else "녹음으로 바꿈")
        if (j.recId != null) { j.mode = mode; j.langs = langs }
        shownMode = mode
        renote()
    }
    private var shownMode = "notes"

    /** 지금 하는 말에 중요 표시. 끊겨 있어도 휴대폰에 적어 두었다가 붙으면 보낸다 */
    private fun mark() {
        val j = job ?: return
        if (Live.state != State.REC) return
        val at = Math.round((SystemClock.elapsedRealtime() - begin) / 100.0) / 10.0
        if (j.marks.isNotEmpty() && at - j.marks.last() < 1) return      // 두 번 눌림
        j.marks = j.marks + at
        store.job = j
        Live.marks = j.marks.size
        renote()
    }

    private fun linked(l: Link) { Live.link = l; ui.post { renote() } }
    private fun renote() { if (worker != null) getSystemService(NotificationManager::class.java).notify(NOTE, note()) }
    private val online = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(n: Network) {      // 와이파이 ↔ LTE: 옛 연결을 기다리지 않고 바로 새로 붙는다
            if (network != null && network != n) sender?.retryNow() else sender?.ring()
            network = n
        }
    }

    private fun f(x: Double) = String.format(Locale.US, "%.2f", x)

    // ---------- 휴대폰의 상태 ----------
    private fun log(s: String) = synchronized(store) { store.event(SimpleDateFormat("HH:mm:ss", Locale.US).format(Date()) + " (${fmtClock((SystemClock.elapsedRealtime() - begin) / 1000.0)}) $s") }

    private fun battery() = getSystemService(BatteryManager::class.java).getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
    private fun heat(): String {
        val t = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0
        return "배터리 온도 ${t / 10}도 · 발열 단계 ${pm.currentThermalStatus}"
    }
    private fun setting() = listOf(
        "배터리 예외 " + (if (pm.isIgnoringBatteryOptimizations(packageName)) "켜짐(제한 없음)" else "꺼짐(기본)"),
        "뒤에서 쓰기 제한 " + (if (getSystemService(ActivityManager::class.java).isBackgroundRestricted) "켜짐" else "없음"),
        "절전 모드 " + (if (pm.isPowerSaveMode) "켜짐" else "꺼짐"),
        "충전 " + (if (getSystemService(BatteryManager::class.java).isCharging) "중" else "안 함")).joinToString(" · ")

    private val phone = object : BroadcastReceiver() {
        override fun onReceive(c: Context?, i: Intent?) {
            val now = SystemClock.elapsedRealtime()
            when (i?.action) {
                Intent.ACTION_SCREEN_OFF -> { if (offSince == 0L) offSince = now; log("화면 꺼짐") }
                Intent.ACTION_SCREEN_ON -> { if (offSince > 0) offTotal += now - offSince; offSince = 0; log("화면 켜짐") }
                Intent.ACTION_POWER_CONNECTED -> log("충전기 꽂음")
                Intent.ACTION_POWER_DISCONNECTED -> log("충전기 뺌")
                PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED -> log("깊은 절전 " + if (pm.isDeviceIdleMode) "들어감" else "나옴")
                PowerManager.ACTION_POWER_SAVE_MODE_CHANGED -> log("절전 모드 " + if (pm.isPowerSaveMode) "켜짐" else "꺼짐")
            }
        }
    }
    private val thermal = PowerManager.OnThermalStatusChangedListener { log("발열 단계 $it") }

    @SuppressLint("UnspecifiedRegisterReceiverFlag")   // 33 아래에는 그 표시가 없고, 시스템만 보내는 알림이다
    private fun listen() {
        val f = IntentFilter().apply {
            for (a in listOf(Intent.ACTION_SCREEN_OFF, Intent.ACTION_SCREEN_ON, Intent.ACTION_POWER_CONNECTED, Intent.ACTION_POWER_DISCONNECTED,
                PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED, PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)) addAction(a)
        }
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(phone, f, RECEIVER_NOT_EXPORTED) else registerReceiver(phone, f)
        pm.addThermalStatusListener(thermal)
        listening = true
        if (!pm.isInteractive) offSince = SystemClock.elapsedRealtime()
    }
    private fun unlisten() {
        if (!listening) return
        listening = false
        unregisterReceiver(phone)
        pm.removeThermalStatusListener(thermal)
    }

    // ---------- 알림 ----------
    private fun channel(id: String, name: String, level: Int): String {
        getSystemService(NotificationManager::class.java).createNotificationChannel(NotificationChannel(id, name, level))
        return id
    }
    private fun openApp() = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)

    private fun note(): Notification {
        val stop = PendingIntent.getService(this, 1, Intent(this, RecService::class.java).setAction(if (Live.state == State.REC) STOP else LATER), PendingIntent.FLAG_IMMUTABLE)
        val rec = Live.state == State.REC
        val b = Notification.Builder(this, channel("rec", "녹음 중", NotificationManager.IMPORTANCE_LOW))
            .setSmallIcon(R.drawable.ic_stat).setColor(getColor(if (shownMode == "translate") R.color.green else R.color.blue)).setContentTitle(if (rec) (if (shownMode == "translate") "번역 중" else "녹음 중") + (if (Live.marks > 0) " · 중요 표시 ${Live.marks}곳" else "") else "노트북으로 보내는 중")
            .setContentText(when { !rec -> "녹음은 끝났고 휴대폰에 저장했어요"; Live.link == Link.ON -> "노트북으로 보내는 중"; Live.link == Link.OFF -> "휴대폰에 저장 중"; Live.link == Link.GONE -> "휴대폰에만 저장 중"; Live.link == Link.LOGIN -> "다시 로그인해 주세요 · 휴대폰에 저장 중"; else -> "연결을 기다리는 중 · 휴대폰에 저장 중" })
            .setWhen(System.currentTimeMillis() - (SystemClock.elapsedRealtime() - begin)).setShowWhen(rec).setUsesChronometer(rec).setOngoing(true).setOnlyAlertOnce(true)
            .setVisibility(Notification.VISIBILITY_PUBLIC).setCategory(Notification.CATEGORY_SERVICE).setContentIntent(openApp())
            .addAction(Notification.Action.Builder(null, if (rec) "중지" else "나중에 보내기", stop).build())
        if (rec) b.addAction(Notification.Action.Builder(null, "중요 표시", PendingIntent.getService(this, 2, Intent(this, RecService::class.java).setAction(MARK), PendingIntent.FLAG_IMMUTABLE)).build())
        if (Build.VERSION.SDK_INT >= 31) b.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        return b.build()
    }

    /** 스스로 멈췄을 때 알린다 */
    private fun warn(s: String) {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        getSystemService(NotificationManager::class.java).notify(NOTE + 1, Notification.Builder(this, channel("warn", "녹음이 멈췄을 때", NotificationManager.IMPORTANCE_HIGH))
            .setSmallIcon(R.drawable.ic_stat).setContentTitle("녹음이 멈췄어요").setContentText(s).setStyle(Notification.BigTextStyle().bigText(s))
            .setContentIntent(openApp()).setAutoCancel(true).build())
    }

    companion object {
        const val START = "start"
        const val STOP = "stop"
        const val SEND = "send"
        const val UPLOAD = "upload"
        const val MODE = "mode"
        const val MARK = "mark"
        const val LATER = "later"
        const val WAKE = "wake"
        const val NOTE = 1
        const val CHUNK = RATE / 10
        const val NEED = 100L shl 20
        const val STOP_AT = 30L shl 20
    }
}
