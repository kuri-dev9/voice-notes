package app.voicenotes.rectest

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.text.style.StyleSpan
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ProgressBar
import android.widget.SeekBar
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlin.concurrent.thread

private const val CLOCK = 52f       // main.xml의 시간 글씨 크기

class MainActivity : Activity() {
    private val ui = Handler(Looper.getMainLooper())
    private val store by lazy { Store(this) }
    private val net by lazy { Net(this) }
    private var player: MediaPlayer? = null
    private var found: String? = null            // 끊긴 녹음을 살렸다는 말
    private var shown = ""
    private var asking = false
    private var mode = "notes"
    private var busy: String? = null             // 연결을 확인하는 중
    private var texts: Any? = null
    private fun <T : View> v(id: Int): T = findViewById(id)
    private fun show(id: Int, on: Boolean) { v<View>(id).visibility = if (on) View.VISIBLE else View.GONE }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.main)
        if (Build.VERSION.SDK_INT in 30..34) window.setDecorFitsSystemWindows(false)
        else if (Build.VERSION.SDK_INT < 30) @Suppress("DEPRECATION") { window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LAYOUT_STABLE or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN }
        val pad = (12 * resources.displayMetrics.density).toInt()
        v<View>(R.id.root).setOnApplyWindowInsetsListener { w, i ->      // 상태 줄, 노치, 아래 단추, 자판에 가리지 않게
            val r = if (Build.VERSION.SDK_INT >= 30) i.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                else @Suppress("DEPRECATION") android.graphics.Insets.of(i.systemWindowInsetLeft, i.systemWindowInsetTop, i.systemWindowInsetRight, i.systemWindowInsetBottom)
            v<View>(R.id.head).setPadding(r.left + pad, r.top + pad, r.right + pad, pad)
            v<View>(R.id.scroll).setPadding(r.left, 0, r.right, r.bottom)
            i
        }
        mode = store.mode
        on(R.id.tabNotes) { pick("notes") }
        on(R.id.tabTr) { pick("translate") }
        on(R.id.go) { if (Live.state == State.REC) send(RecService.STOP) else if (Live.state == State.IDLE) ask() }
        on(R.id.later) { send(RecService.LATER) }
        on(R.id.scan) { scan() }
        on(R.id.paste) { paste() }
        on(R.id.login) { net.origin?.let { password(it, null) } }
        on(R.id.forget) { askTo("연결을 바꿀까요?", "이 휴대폰에 저장한 로그인을 지워요. 노트북 화면의 QR을 다시 찍고 비밀번호를 넣으면 연결돼요.", "바꾸기") { net.forget() } }
        on(R.id.send) { store.job?.let { send(if (it.state == "ACTIVE") RecService.SEND else RecService.UPLOAD) } }
        on(R.id.leave) { store.job = null }
        on(R.id.play) { play() }
        on(R.id.more) { show(R.id.detail, v<View>(R.id.detail).visibility != View.VISIBLE); v<Button>(R.id.more).text = if (v<View>(R.id.detail).visibility == View.VISIBLE) "접기" else "자세히" }
        on(R.id.copy) {
            getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("녹음 결과", store.lastReport))
            if (Build.VERSION.SDK_INT < 33) toast("복사했어요")      // 13부터는 시스템이 알려 준다
        }
        on(R.id.battery) { settings() }
        v<SeekBar>(R.id.seek).setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(s: SeekBar, p: Int, user: Boolean) { if (user) player?.seekTo(p) }
            override fun onStartTrackingTouch(s: SeekBar) {}
            override fun onStopTrackingTouch(s: SeekBar) {}
        })
        v<Spinner>(R.id.langs).onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(p: AdapterView<*>?, w: View?, at: Int, id: Long) {
                val x = options()[at].first
                if (x == store.langs(mode)) return
                store.setLangs(mode, x)
                changed()
            }
            override fun onNothingSelected(p: AdapterView<*>?) {}
        }
        v<CheckBox>(R.id.one).apply { isChecked = store.one; setOnCheckedChangeListener { _, x -> store.one = x } }
        v<Spinner>(R.id.mic).apply {
            adapter = object : ArrayAdapter<String>(this@MainActivity, android.R.layout.simple_spinner_item, listOf("기본", "다른 방식 (시험용)")) {
                override fun getView(p: Int, w: View?, g: android.view.ViewGroup) = super.getView(p, w, g).also { (it as TextView).text = "마이크: ${getItem(p)}  ▾"; it.setTextColor(getColor(R.color.gray)) }
            }.apply { setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item) }
            setSelection(if (Live.otherMic) 1 else 0)
            onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(p: AdapterView<*>?, w: View?, at: Int, id: Long) { Live.otherMic = at == 1 }
                override fun onNothingSelected(p: AdapterView<*>?) {}
            }
        }
        drawMode()
    }
    private fun on(id: Int, f: () -> Unit) = v<View>(id).setOnClickListener { f(); draw() }

    override fun onStart() {
        super.onStart()
        shown = ""
        if (Live.state == State.IDLE) thread {
            val m = store.recover()
            val j = store.job
            ui.post {
                if (m != null) found = m
                // 앱이 꺼졌거나 미뤄 둔 녹음: 노트북이 아직 기다리면 같은 녹음에 이어 보낸다 (새로 만들지 않는다)
                if (Live.state == State.IDLE && j?.state == "ACTIVE" && j.recId != null && net.auth() != null && !isFinishing) send(RecService.SEND)
                shown = ""
            }
        }
        tick.run()
    }
    override fun onStop() { ui.removeCallbacks(tick); stopPlay(); super.onStop() }      // 화면이 꺼지면 그리지 않는다

    private val tick = object : Runnable {
        override fun run() { draw(); ui.postDelayed(this, 300) }
    }
    private fun set(id: Int, t: CharSequence) { v<TextView>(id).let { if (it.text.toString() != t.toString()) it.text = t } }

    private fun draw() {
        val s = Live.state
        val sec = (SystemClock.elapsedRealtime() - Live.since) / 1000.0
        val l = Live.link
        val origin = net.origin
        val ready = origin != null && net.auth() != null
        if (s == State.REC) set(R.id.clock, fmtClock(sec))
        // 번역하는 동안에는 시간과 주소를 줄여 번역 자리를 넓힌다
        val wide = s == State.REC && mode == "translate"
        v<TextView>(R.id.clock).let { val z = if (wide) 28f else CLOCK; if (it.tag != z) { it.tag = z; it.textSize = z } }
        set(R.id.now, when {
            s == State.IDLE -> if (ready) "화면을 꺼도 녹음하고 노트북으로 보내요" else "노트북에 연결하지 않으면\n휴대폰에만 저장돼요"
            s == State.SAVING -> "저장하고 있어요"
            s == State.SENDING -> if (Live.progress >= 0) "전체 소리를 올리는 중 ${Live.progress}%" else if (l == Link.ON) "남은 소리를 보내고 있어요" else "휴대폰에는 저장했어요\n노트북과 연결을 기다리는 중이에요"
            Live.silenced -> "전화나 다른 앱이 마이크를 쓰고 있어요\n끝나면 저절로 이어져요"
            Live.zero > 2 -> "마이크에서 소리가 안 들어와요\n마이크 사용이 꺼져 있는지 봐 주세요"
            sec < 1 -> "마이크를 켜고 있어요"
            Live.quiet && l == Link.ON -> "소리가 작아요\n휴대폰을 가까이 두세요"
            else -> (if (Live.rms < Meter.QUIET) "지금은 조용해요" else "소리가 들어와요") + "\n화면을 꺼도 돼요"
        })
        show(R.id.level, s == State.REC)
        if (s == State.REC) v<ProgressBar>(R.id.level).progress = bar(Live.rms)
        set(R.id.link, busy ?: when {
            origin == null -> "노트북에 연결해 주세요"
            !ready -> "로그인이 풀렸어요"
            s == State.IDLE || Live.progress >= 0 -> "노트북에 연결돼 있어요"
            l == Link.ON -> "노트북으로 보내는 중"
            l == Link.GONE -> "휴대폰에만 저장 중"
            else -> "연결을 기다리는 중 · 휴대폰에 저장 중"
        })
        set(R.id.linkNote, Live.server ?: when {
            origin == null -> "노트북 화면의 [설정] → [휴대폰] → [2. 외부 주소]의 QR을 찍어요."
            !ready -> "비밀번호를 넣으면 이어서 보내요. 녹음한 소리는 휴대폰에 있어요."
            l == Link.GONE && s == State.REC -> "연결이 오래 끊겨 노트북이 먼저 마무리했어요. 녹음을 마친 뒤 전체 소리를 올릴 수 있어요."
            else -> Uri.parse(origin).host ?: ""
        })
        show(R.id.linkNote, !(wide && l == Link.ON && Live.server == null))
        show(R.id.login, origin != null && !ready && busy == null)
        show(R.id.scan, !ready && busy == null)
        show(R.id.paste, !ready && busy == null)
        show(R.id.forget, ready && (s == State.IDLE || l == Link.WAITING))
        drawText(s)
        player?.let { if (it.isPlaying) v<SeekBar>(R.id.seek).progress = it.currentPosition }
        val msg = listOfNotNull(found, Live.notice).joinToString("\n")
        set(R.id.notice, msg); show(R.id.notice, msg.isNotEmpty())

        val j = if (s == State.IDLE) store.job else null
        val key = "$s|$mode|$ready|${j?.state}|${store.lastSummary}"
        if (key == shown) return
        shown = key
        v<Button>(R.id.go).apply {
            text = when (s) { State.IDLE -> if (mode == "translate") "번역 시작" else "녹음 시작"; State.REC -> "중지"; State.SAVING -> "저장 중"; State.SENDING -> "보내는 중" }
            backgroundTintList = ColorStateList.valueOf(getColor(if (s == State.REC) R.color.red else color()))
            isEnabled = s == State.IDLE || s == State.REC
            alpha = if (isEnabled) 1f else .6f
        }
        show(R.id.later, s == State.SENDING)
        show(R.id.mic, s == State.IDLE)
        show(R.id.one, s == State.IDLE)
        if (s != State.IDLE) stopPlay()
        v<View>(R.id.langs).isEnabled = s == State.IDLE || s == State.REC
        val part = fmtMin((j?.acked ?: 0) / 2.0 / RATE)
        val all = fmtMin((j?.size ?: 0) / 2.0 / RATE)
        show(R.id.rest, j != null && (j.state == "DONE" || ready || j.recId != null))
        if (j != null) {
            set(R.id.restText, when (j.state) {
                "DONE" -> "노트북에 저장했어요. 노트북 화면에서 글을 볼 수 있어요."
                "GONE" -> "연결이 오래 끊겨 노트북에는 앞의 ${part}만 있어요. 휴대폰에는 전체 ${all}가 있어요. 전체를 올리면 노트북에 녹음이 하나 더 생겨요."
                "UNSENT" -> "이 녹음은 휴대폰에만 있어요 ($all). 노트북에 올릴까요?"
                else -> "아직 다 보내지 못했어요 ($part / $all)."
            })
            show(R.id.send, j.state != "DONE")
            show(R.id.leave, j.state != "DONE")
            v<Button>(R.id.send).apply { text = if (j.state == "ACTIVE") "이어서 보내기" else if (j.upload != null) "이어서 올리기" else "전체 소리 올리기"; isEnabled = ready }
        }
        val sum = store.lastSummary
        show(R.id.result, s == State.IDLE && sum != null)
        v<TextView>(R.id.summary).text = sum
        v<TextView>(R.id.why).text = store.lastReport.ifEmpty { store.lastWhy }
    }

    private fun drawText(s: State) {
        val tr = mode == "translate"
        val rows = if (s == State.IDLE) listOf() else Live.lines.takeLast(4)      // 끝나면 노트북에서 본다
        val now = if (s == State.REC) Live.open else ""
        val draft = if (s == State.REC && tr) Live.draft else ""
        val all = listOf(rows, now, draft, tr)
        if (all == texts) return
        texts = all
        val t = SpannableStringBuilder()
        fun add(x: String, vararg span: Any) { val a = t.length; t.append(x); span.forEach { t.setSpan(it, a, t.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE) } }
        val gray = getColor(R.color.gray)
        if (tr) {
            // 번역: 방금 한 말이 맨 위에 크게. 화면을 밀지 않아도 보이고, 임시 번역은 흐리게 있다가 그 자리에서 바뀐다
            fun big() = RelativeSizeSpan(1.5f)
            if (now.isNotEmpty() || draft.isNotEmpty()) {
                if (draft.isNotEmpty()) add(tail(draft, 90) + "\n", big(), ForegroundColorSpan(gray))
                if (now.isNotEmpty()) add(tail(now, 90) + "\n", ForegroundColorSpan(gray))
            }
            val latest = rows.indexOfLast { it.tr != null }
            for (i in rows.indices.reversed()) {
                val r = rows[i]
                if (t.isNotEmpty()) t.append("\n")
                // 크게 보이는 것은 가장 최근 번역 하나. 번역이 없는 말(한국어)은 짧게 작은 글씨로 두어 번역을 밀어내지 않는다
                if (r.tr == null) { add(tail(r.text, 60) + "\n", ForegroundColorSpan(gray)); continue }
                add(tail(r.tr, 120) + "\n", *listOfNotNull(if (i == latest) big() else null, if (r.soft) ForegroundColorSpan(gray) else null).toTypedArray())
                add(tail(r.text, 60) + "\n", ForegroundColorSpan(gray))
            }
            while (t.isNotEmpty() && t[t.length - 1] == '\n') t.delete(t.length - 1, t.length)
        } else {
            var who = ""
            for (r in rows) {
                if (t.isNotEmpty()) t.append("\n")
                if (r.who != who) { who = r.who; add(r.who + "\n", ForegroundColorSpan(gray), StyleSpan(Typeface.BOLD)) }
                if (r.tr != null) { add(tail(r.tr, 120)); add("\n" + tail(r.text, 120), ForegroundColorSpan(gray)) } else add(tail(r.text, 160))
            }
            if (now.isNotEmpty()) { if (t.isNotEmpty()) t.append("\n"); add(tail(now, 160), ForegroundColorSpan(gray)) }
        }
        v<TextView>(R.id.text).text = t
        show(R.id.text, t.isNotEmpty())
    }

    // ---------- 녹음과 번역, 언어 ----------
    private fun options() = if (mode == "translate") TR_LANGS else NOTE_LANGS
    private fun color() = if (mode == "translate") R.color.green else R.color.blue

    private fun pick(m: String) {
        if (m == mode || Live.state == State.SAVING || Live.state == State.SENDING) return
        mode = m
        store.mode = m
        drawMode()
        changed()
    }
    /** 녹음 중이면 같은 녹음을 이어 가며 받아쓰는 방법만 바꾼다 */
    private fun changed() { if (Live.state == State.REC) send(RecService.MODE) }

    private fun drawMode() {
        v<View>(R.id.head).setBackgroundColor(getColor(color()))
        for ((id, m) in listOf(R.id.tabNotes to "notes", R.id.tabTr to "translate")) v<Button>(id).apply {
            isSelected = m == mode
            if (isSelected) setBackgroundResource(R.drawable.tab_on) else setBackgroundColor(Color.TRANSPARENT)
            setTextColor(if (isSelected) getColor(color()) else Color.WHITE)
        }
        v<Spinner>(R.id.langs).apply {
            adapter = object : ArrayAdapter<String>(this@MainActivity, android.R.layout.simple_spinner_item, options().map { it.second }) {
                override fun getView(p: Int, w: View?, g: android.view.ViewGroup) = super.getView(p, w, g).also { (it as TextView).text = "언어: ${getItem(p)}  ▾" }
            }.apply { setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item) }
            setSelection(options().indexOfFirst { it.first == store.langs(mode) }.coerceAtLeast(0))
        }
        shown = ""
    }

    // ---------- 노트북 연결 ----------
    private fun scan() {
        val o = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).enableAutoZoom().build()
        GmsBarcodeScanning.getClient(this, o).startScan().addOnSuccessListener { offer(it.rawValue ?: "") }
            .addOnFailureListener { tell("QR을 찍는 화면을 열지 못했어요", "처음에는 Google Play가 준비하는 데 조금 걸려요. 잠시 뒤 다시 하거나 [주소 붙여넣기]를 써 주세요.") }
    }

    private fun paste() {
        val e = field("https://…", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        dialog("노트북의 외부 주소", "노트북 화면의 [설정] → [휴대폰]에서 주소를 복사해 붙여 넣어요.", e, "다음") { offer(e.text.toString()) }
    }

    private fun offer(text: String) {
        val (o, why) = readAddress(text)
        if (o == null) return tell("연결할 수 없는 주소예요", why!!)
        val host = Uri.parse(o).host!!
        val odd = if (host.endsWith(".trycloudflare.com")) "" else "\n\n평소 쓰는 외부 주소와 모양이 달라요. 내 노트북 화면에 나온 주소가 맞을 때만 연결하세요."
        askTo("이 주소에 연결할까요?", "$host\n\n노트북 화면에 나온 주소와 같은지 봐 주세요.$odd", "연결") {
            busy = "주소를 확인하는 중"
            val old = net.origin
            thread {
                val bad = net.probe(o)
                ui.post {
                    busy = null
                    if (isFinishing) return@post
                    if (bad != null) tell("연결하지 못했어요", bad)
                    else if (o == old && net.auth() != null) toast("이미 연결돼 있어요")
                    else password(o, if (old != null && old != o) "주소가 바뀌었어요. 같은 노트북인지 앱이 확인할 방법이 없어서, 안전하게 비밀번호를 한 번 더 물어요." else null)
                }
            }
        }
    }

    private fun password(o: String, note: String?) {
        val e = field("비밀번호", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        dialog("비밀번호", (note?.plus("\n\n") ?: "") + "노트북의 [설정] → [휴대폰]에서 정한 비밀번호예요. 휴대폰에는 저장하지 않아요.", e, "로그인") {
            val p = e.text.toString()
            e.text.clear()
            if (p.isEmpty()) return@dialog
            busy = "로그인하는 중"
            thread {
                val bad = try { net.login(o, p) } catch (x: Exception) { "로그인을 안전하게 저장하지 못했어요 (${x.javaClass.simpleName})" }
                ui.post {
                    busy = null
                    shown = ""
                    if (isFinishing) return@post
                    if (bad != null) password(o, bad) else { toast("노트북에 연결했어요"); if (Live.state != State.IDLE) send(RecService.WAKE) }
                }
            }
        }
    }

    private fun field(hint: String, type: Int) = EditText(this).apply {
        this.hint = hint; inputType = type; isSingleLine = true
        importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
    }
    private fun dialog(title: String, text: String, e: EditText, yes: String, f: () -> Unit) {
        val m = (20 * resources.displayMetrics.density).toInt()
        val box = FrameLayout(this).apply { setPadding(m, 0, m, 0); addView(e) }
        val d = AlertDialog.Builder(this).setTitle(title).setMessage(text).setView(box).setNegativeButton("취소", null).setPositiveButton(yes) { _, _ -> f(); draw() }.create()
        d.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_VISIBLE)
        d.show()
        e.requestFocus()
    }
    private fun askTo(title: String, text: String, yes: String, f: () -> Unit) { AlertDialog.Builder(this).setTitle(title).setMessage(text).setNegativeButton("취소", null).setPositiveButton(yes) { _, _ -> f(); draw() }.show() }
    private fun tell(title: String, text: String) { AlertDialog.Builder(this).setTitle(title).setMessage(text).setPositiveButton("확인", null).show() }

    // ---------- 시작과 권한 ----------
    private fun has(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    private fun ask() {
        val j = store.job
        if (j != null && j.state != "DONE" && (j.recId != null || net.origin != null))
            return askTo("앞 녹음을 노트북에 다 보내지 않았어요", "새로 시작하면 앞 녹음은 휴대폰에만 남아요 (Music/VoiceNotes).", "새로 시작") { store.job = null; ask() }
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
        tell("마이크 권한이 필요해요", "앱 정보의 [권한]에서 마이크를 켜 주세요.")
        settings()
    }

    private fun begin() {
        found = null
        send(RecService.START)
        if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS)) toast("알림이 꺼져 있어 '녹음 중' 알림은 보이지 않아요. 녹음은 돼요.")
    }

    private fun send(a: String) {
        val i = Intent(this, RecService::class.java).setAction(a).putExtra("mode", mode).putExtra("langs", store.langs(mode))
        try { if (a in setOf(RecService.START, RecService.SEND, RecService.UPLOAD)) startForegroundService(i) else startService(i) } catch (e: Exception) { Live.notice = "실패했어요 (${e.javaClass.simpleName}). 다시 눌러 주세요." }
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
        show(R.id.seek, false)
        v<Button>(R.id.play).text = "들어 보기"
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()
}
