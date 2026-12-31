package app.voicenotes.rectest

import android.Manifest
import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.view.View
import android.view.WindowInsets
import android.widget.Button
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import kotlin.concurrent.thread

class MainActivity : Activity() {
    private val ui = Handler(Looper.getMainLooper())
    private val store by lazy { Store(this) }
    private var player: MediaPlayer? = null
    private var found: String? = null            // 끊긴 녹음을 살렸다는 말
    private var shown: State? = null
    private var asking = false
    private fun <T : View> v(id: Int): T = findViewById(id)

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.main)
        val root = v<View>(R.id.root)
        root.setOnApplyWindowInsetsListener { w, i ->      // 상태 줄, 노치, 아래 단추에 가리지 않게
            if (Build.VERSION.SDK_INT >= 30) i.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()).let { w.setPadding(it.left, it.top, it.right, it.bottom) }
            else @Suppress("DEPRECATION") w.setPadding(i.systemWindowInsetLeft, i.systemWindowInsetTop, i.systemWindowInsetRight, i.systemWindowInsetBottom)
            i
        }
        v<Button>(R.id.go).setOnClickListener { if (Live.state == State.REC) send(RecService.STOP) else if (Live.state == State.IDLE) ask() }
        v<Button>(R.id.play).setOnClickListener { play() }
        v<Button>(R.id.copy).setOnClickListener {
            getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("시험 결과", store.lastReport))
            if (Build.VERSION.SDK_INT < 33) toast("복사했어요")      // 13부터는 시스템이 알려 준다
        }
        v<Button>(R.id.battery).setOnClickListener { settings() }
        v<SeekBar>(R.id.seek).setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(s: SeekBar, p: Int, user: Boolean) { if (user) player?.seekTo(p) }
            override fun onStartTrackingTouch(s: SeekBar) {}
            override fun onStopTrackingTouch(s: SeekBar) {}
        })
    }

    override fun onStart() {
        super.onStart()
        shown = null
        if (Live.state == State.IDLE) thread { store.recover()?.let { m -> ui.post { found = m; shown = null } } }
        tick.run()
    }
    override fun onStop() { ui.removeCallbacks(tick); stopPlay(); super.onStop() }

    private val tick = object : Runnable {
        override fun run() { draw(); ui.postDelayed(this, 300) }
    }

    private fun draw() {
        val s = Live.state
        if (s != State.IDLE) {
            val sec = (SystemClock.elapsedRealtime() - Live.since) / 1000.0
            if (s == State.REC) v<TextView>(R.id.clock).text = fmtClock(sec)
            v<TextView>(R.id.now).text = when {
                s == State.SAVING -> "저장하고 있어요"
                Live.silenced -> "전화나 다른 앱이 마이크를 쓰고 있어요\n끝나면 저절로 이어져요"
                Live.zero > 2 -> "마이크에서 소리가 안 들어와요\n마이크 사용이 꺼져 있는지 봐 주세요"
                sec < 1 -> "마이크를 켜고 있어요"
                Live.rms < Meter.QUIET -> "녹음 중 · 지금은 조용해요\n화면을 꺼도 돼요"
                else -> "녹음 중 · 소리가 들어와요\n화면을 꺼도 돼요"
            }
        }
        player?.let { if (it.isPlaying) v<SeekBar>(R.id.seek).progress = it.currentPosition }
        val msg = listOfNotNull(found, Live.notice).joinToString("\n")
        v<TextView>(R.id.notice).apply { if (text.toString() != msg) text = msg; visibility = if (msg.isEmpty()) View.GONE else View.VISIBLE }
        if (s == shown) return
        shown = s
        v<Button>(R.id.go).apply {
            text = when (s) { State.IDLE -> "녹음 시작"; State.REC -> "중지"; State.SAVING -> "저장 중" }
            backgroundTintList = ColorStateList.valueOf(getColor(if (s == State.REC) R.color.red else R.color.blue))
            isEnabled = s != State.SAVING
        }
        if (s == State.IDLE) v<TextView>(R.id.now).text = "" else stopPlay()
        val sum = store.lastSummary
        v<View>(R.id.result).visibility = if (s == State.IDLE && sum != null) View.VISIBLE else View.GONE
        v<TextView>(R.id.summary).text = sum
        v<TextView>(R.id.why).text = store.lastWhy
    }

    // ---------- 시작과 권한 ----------
    private fun has(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    private fun ask() {
        if (has(Manifest.permission.RECORD_AUDIO)) return begin()
        if (asking) return
        asking = true
        requestPermissions(listOfNotNull(Manifest.permission.RECORD_AUDIO, if (Build.VERSION.SDK_INT >= 33) Manifest.permission.POST_NOTIFICATIONS else null).toTypedArray(), 1)
    }

    override fun onRequestPermissionsResult(code: Int, p: Array<String>, r: IntArray) {
        super.onRequestPermissionsResult(code, p, r)
        asking = false
        if (r.isEmpty()) return
        if (has(Manifest.permission.RECORD_AUDIO)) return begin()
        Live.notice = "마이크를 쓰게 해 주셔야 녹음할 수 있어요. 아래 [배터리 설정 열기]로 앱 정보를 열어 [권한]에서 마이크를 켜 주세요."
    }

    private fun begin() {
        found = null
        send(RecService.START)
        if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS)) toast("알림이 꺼져 있어 '녹음 중' 알림은 보이지 않아요. 녹음은 돼요.")
    }

    private fun send(a: String) {
        val i = Intent(this, RecService::class.java).setAction(a)
        try { if (a == RecService.START) startForegroundService(i) else startService(i) } catch (e: Exception) { Live.notice = "실패했어요 (${e.javaClass.simpleName}). 다시 눌러 주세요." }
    }

    private fun settings() {
        try { startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))) } catch (_: Exception) { toast("설정을 열지 못했어요") }
    }

    // ---------- 들어 보기 ----------
    private fun play() {
        if (player != null) return stopPlay()
        val uri = store.lastUri ?: return
        val p = MediaPlayer()
        try {
            p.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            p.setDataSource(this, uri)
            p.prepare()
        } catch (_: Exception) { p.release(); return toast("소리 파일을 열지 못했어요. 지웠거나 옮겼을 수 있어요.") }
        p.setOnCompletionListener { stopPlay() }
        v<SeekBar>(R.id.seek).apply { max = p.duration; progress = 0; visibility = View.VISIBLE }
        v<Button>(R.id.play).text = "멈추기"
        player = p
        p.start()
    }
    private fun stopPlay() {
        player?.release()
        player = null
        v<SeekBar>(R.id.seek).visibility = View.GONE
        v<Button>(R.id.play).text = "들어 보기"
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()
}
