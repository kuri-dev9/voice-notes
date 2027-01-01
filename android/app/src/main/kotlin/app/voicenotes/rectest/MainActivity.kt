package app.voicenotes.rectest

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.text.SpannableStringBuilder
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.view.View
import android.view.WindowManager
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.ProgressBar
import android.widget.Spinner
import android.widget.TextView
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlin.concurrent.thread

class MainActivity : Page() {
    private lateinit var sound: Sound
    private var pick = Pick()
    private var found: String? = null            // 끊긴 녹음을 살렸다는 말
    private var shown = ""
    private var asking = false
    private var mode = "notes"
    private var busy: String? = null             // 연결을 확인하는 중
    private var texts: Any? = null
    private var checking = false                 // 새 버전을 확인하는 중
    private var awake = false                    // 화면이 꺼지지 않게 하는 중
    private var left = listOf<Triple<String, Long, Boolean>>()       // 휴대폰에 남은 소리
    private var looked = 0L                      // 남은 소리를 마지막으로 본 때
    private var gap = 10_000L

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.main)
        bars(R.id.scroll)
        sound = Sound(this, v(R.id.seek), v(R.id.play), "들어 보기")
        mode = store.mode
        on(R.id.tabNotes) { pick("notes") }
        on(R.id.tabTr) { pick("translate") }
        on(R.id.go) { if (Live.state == State.REC) send(RecService.STOP) else if (Live.state == State.IDLE) ask() }
        on(R.id.later) { store.later = store.job?.uri; send(RecService.LATER) }
        on(R.id.scan) { scan() }
        on(R.id.paste) { paste() }
        on(R.id.login) { net.origin?.let { password(it, null) } }
        on(R.id.forget) { askTo("연결을 바꿀까요?", "이 휴대폰에 저장한 로그인을 지워요. 노트북 화면의 QR을 다시 찍고 비밀번호를 넣으면 연결돼요.", "바꾸기") { net.forget() } }
        on(R.id.send) { store.later = null; store.job?.let { send(if (it.state == "ACTIVE") RecService.SEND else RecService.UPLOAD) } }
        on(R.id.leave) { store.job = null }
        on(R.id.play) { sound.toggle(store.lastUri) }
        on(R.id.past) { startActivity(Intent(this, ListActivity::class.java)) }
        on(R.id.openNote) { store.job?.recId?.let { startActivity(Intent(this, NoteActivity::class.java).putExtra("id", it)) } }
        on(R.id.orig) { store.orig = !store.orig }
        on(R.id.pick) { choose(Live.lines, pick) { pick = it } }
        on(R.id.more) { show(R.id.detail, v<View>(R.id.detail).visibility != View.VISIBLE); v<Button>(R.id.more).text = if (v<View>(R.id.detail).visibility == View.VISIBLE) "접기" else "자세히" }
        on(R.id.copy) { copy(store.lastReport) }
        v<CheckBox>(R.id.keep).apply { isChecked = store.keep; setOnCheckedChangeListener { _, x -> store.keep = x } }
        on(R.id.clean) { clean() }
        on(R.id.battery) { settings() }
        on(R.id.update) { upgrade() }
        on(R.id.version) { if (!checking) { Up.note = null; check(true) } }
        v<Button>(R.id.version).text = "시험판 ${packageManager.getPackageInfo(packageName, 0).versionName?.removePrefix("test-")} · 새 버전 확인"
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
        looked = 0; gap = 10_000
        if (Live.state == State.IDLE && (Up.checked == 0L || SystemClock.elapsedRealtime() - Up.checked > 6 * 3600_000L)) check(false)
        if (Live.state == State.IDLE) thread {
            val m = store.recover()
            val j = store.job
            ui.post {
                if (m != null) found = m
                // 앱이 꺼졌거나 미뤄 둔 녹음: 노트북이 아직 기다리면 같은 녹음에 이어 보낸다 (새로 만들지 않는다)
                if (Live.state == State.IDLE && j?.state == "ACTIVE" && j.uri != store.later && j.recId != null && net.auth() != null && !isFinishing) send(RecService.SEND)
                shown = ""
            }
        }
        tick.run()
    }
    override fun onStop() { ui.removeCallbacks(tick); sound.stop(); super.onStop() }      // 화면이 꺼지면 그리지 않는다

    private val tick = object : Runnable {
        override fun run() { draw(); ui.postDelayed(this, 300) }
    }

    override fun draw() {
        val s = Live.state
        val sec = (SystemClock.elapsedRealtime() - Live.since) / 1000.0
        val l = Live.link
        val origin = net.origin
        val ready = origin != null && net.auth() != null
        if (s == State.REC) set(R.id.clock, fmtClock(sec))
        // 번역하는 동안에는 시간을 상태 줄에 합치고 주소와 소리 막대를 숨기고 단추를 낮춰, 통역 자리를 넓힌다
        val wide = s == State.REC && mode == "translate"
        show(R.id.clock, !wide)
        val sending = wide && l == Link.ON && Live.server == null
        if (awake != wide) { awake = wide; if (wide) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON); v<TextView>(R.id.now).minLines = if (wide) 1 else 2
            v<View>(R.id.go).apply { layoutParams = layoutParams.apply { height = ((if (wide) 52 else 68) * resources.displayMetrics.density).toInt() } } }      // 들고 보는 동안 꺼지지 않게
        show(R.id.linkCard, !sending)
        set(R.id.now, (if (wide) fmtClock(sec) + " · " else "") + when {
            s == State.IDLE -> if (ready) "화면을 꺼도 녹음하고 노트북으로 보내요" else "노트북에 연결하지 않으면\n휴대폰에만 저장돼요"
            s == State.SAVING -> "저장하고 있어요"
            s == State.SENDING -> if (Live.progress >= 0) "전체 소리를 올리는 중 ${Live.progress}%" else if (l == Link.ON) "남은 소리를 보내고 있어요" else "휴대폰에는 저장했어요\n노트북과 연결을 기다리는 중이에요"
            Live.silenced -> "전화나 다른 앱이 마이크를 쓰고 있어요\n끝나면 저절로 이어져요"
            Live.zero > 2 -> "마이크에서 소리가 안 들어와요\n마이크 사용이 꺼져 있는지 봐 주세요"
            sec < 1 -> "마이크를 켜고 있어요"
            Live.quiet && l == Link.ON -> "소리가 작아요\n휴대폰을 가까이 두세요"
            sending -> "노트북으로 보내는 중 · 화면을 꺼도 돼요"
            else -> (if (Live.rms < Meter.QUIET) "지금은 조용해요" else "소리가 들어와요") + "\n화면을 꺼도 돼요"
        })
        show(R.id.level, s == State.REC && !wide)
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
        show(R.id.login, origin != null && !ready && busy == null)
        show(R.id.scan, !ready && busy == null)
        show(R.id.paste, !ready && busy == null)
        show(R.id.forget, ready && (s == State.IDLE || l == Link.WAITING))
        drawText(s)
        if (s == State.IDLE) look()
        Up.ask?.let { a -> if (s == State.IDLE) { Up.ask = null; try { startActivity(a) } catch (e: Exception) { Up.note = "설치 화면을 열지 못했어요 (${e.javaClass.simpleName})." } } }
        val r = Up.release
        show(R.id.updateCard, s == State.IDLE && (r != null || Up.note != null))
        show(R.id.version, s == State.IDLE)
        set(R.id.updateText, listOfNotNull(if (r != null) "새 버전(시험판 ${r.code})이 있어요." else null, Up.note).joinToString("\n"))
        show(R.id.update, r != null)
        v<View>(R.id.update).isEnabled = !Up.busy
        if (r != null) set(R.id.update, if (!Up.busy) "업데이트 (${fmtSize(r.size)})" else if (Up.percent > 100) "설치하는 중" else "내려받는 중 ${Up.percent}%")
        sound.tick()
        val msg = listOfNotNull(found, Live.notice).joinToString("\n")
        set(R.id.notice, msg); show(R.id.notice, msg.isNotEmpty())

        val j = if (s == State.IDLE) store.job else null
        val key = "$s|$mode|$ready|${j?.state}|${store.lastSummary}|${store.lastUri}|$left"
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
        show(R.id.past, ready && s != State.REC)
        show(R.id.one, s == State.IDLE)
        show(R.id.keepCard, s == State.IDLE)
        if (s != State.IDLE) { looked = 0; gap = 10_000 }
        if (s != State.IDLE) sound.reset()
        v<View>(R.id.langs).isEnabled = s == State.IDLE || s == State.REC
        val part = fmtMin((j?.acked ?: 0) / 2.0 / RATE)
        val all = fmtMin((j?.size ?: 0) / 2.0 / RATE)
        show(R.id.rest, j != null && (j.state == "DONE" || ready || j.recId != null))
        if (j != null) {
            set(R.id.restText, when (j.state) {
                "DONE" -> "노트북에 저장했어요."
                "GONE" -> "연결이 오래 끊겨 노트북에는 앞의 ${part}만 있어요. 휴대폰에는 전체 ${all}가 있어요. 전체를 올리면 노트북에 녹음이 하나 더 생겨요."
                "UNSENT" -> "이 녹음은 휴대폰에만 있어요 ($all). 노트북에 올릴까요?"
                else -> "아직 다 보내지 못했어요 ($part / $all)."
            })
            show(R.id.openNote, j.state == "DONE" && ready && j.recId != null)
            show(R.id.send, j.state != "DONE")
            show(R.id.leave, j.state != "DONE")
            v<Button>(R.id.send).apply { text = if (j.state == "ACTIVE") "이어서 보내기" else if (j.upload != null) "이어서 올리기" else "전체 소리 올리기"; isEnabled = ready }
        }
        val sum = store.lastSummary
        show(R.id.result, s == State.IDLE && sum != null)
        v<TextView>(R.id.summary).text = sum
        show(R.id.play, store.lastUri != null)
        if (store.lastUri == null) sound.reset()
        val only = left.count { !it.third }
        set(R.id.keepNote, if (left.isEmpty()) "휴대폰에 남은 소리가 없어요." else "휴대폰에 남은 소리 ${left.size}개, ${fmtSize(left.sumOf { it.second })}" + if (only > 0) " (노트북에 없는 것 ${only}개)" else "")
        show(R.id.clean, left.isNotEmpty())
        v<TextView>(R.id.why).text = store.lastReport.ifEmpty { store.lastWhy }
    }

    // ---------- 새 버전 ----------
    /** byHand: 사용자가 눌렀을 때만 없거나 안 된 것을 알린다 */
    private fun check(byHand: Boolean) {
        checking = true
        work({ findUpdate(this) }, { checking = false; if (byHand) tell("새 버전 확인", it) }) { checking = false; if (byHand) { if (it == null) toast("지금 쓰는 것이 가장 새 버전이에요.") else v<View>(R.id.scroll).scrollTo(0, 0) } }
    }

    private fun upgrade() {
        val r = Up.release ?: return
        if (Up.busy) return
        Up.note = null
        if (!packageManager.canRequestPackageInstalls())
            return askTo("처음 한 번 설치를 허용해 주세요", "다음 화면에서 Voice Notes의 [이 출처 허용]을 켜고 돌아와 [업데이트]를 다시 눌러 주세요. 이 앱은 자기 새 버전만 설치해요.", "설정 열기") {
                try { startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.fromParts("package", packageName, null))) } catch (_: Exception) { settings() }
            }
        askTo("시험판 ${r.code}로 바꿀까요?", "약 ${fmtSize(r.size)}를 내려받아 설치해요. 설치되면 앱이 닫히니 다시 열어 주세요. 노트북 연결과 설정은 그대로예요.", "내려받기") {
            if (Live.state != State.IDLE || Up.busy) return@askTo
            Up.step(0)
            val app = applicationContext
            thread { try { update(app, r) } catch (e: Exception) { Up.step(-1); Up.note = (e as? Told)?.message ?: "업데이트하지 못했어요 (${e.javaClass.simpleName})." } }
        }
    }

    /** 휴대폰에 남은 소리를 세고, 지울 차례인 것은 노트북에 있는지 확인해 지운다. 확인이 안 되면 묻는 사이를 10초에서 5분까지 늘린다 */
    private fun look() {
        val now = SystemClock.elapsedRealtime()
        if (looked != 0L && now - looked < gap) return
        looked = now
        work({ if (store.clears().isNotEmpty() && net.auth() != null) tidy(store, net); store.clears().isEmpty() to store.left() }) { (none, l) -> left = l; gap = if (none) 10_000 else (gap * 2).coerceAtMost(300_000) }
    }

    private fun clean() {
        val all = left
        val only = all.count { !it.third }
        askTo("휴대폰에 남은 소리를 지울까요?", "${all.size}개, ${fmtSize(all.sumOf { it.second })}를 지워요. 노트북에 있는 녹음은 그대로예요." +
            if (only > 0) "\n\n이 가운데 ${only}개는 노트북에 다 보냈는지 확인되지 않았어요. 지우면 되돌릴 수 없어요." else "", "지우기") {
            if (Live.state != State.IDLE) return@askTo
            sound.reset()
            store.job?.let { j -> if (j.state != "DONE" && all.any { it.first == j.uri }) store.job = null }
            work({ all.count { !store.erase(it.first) } to store.left() }) { (bad, now) -> left = now; if (bad > 0) tell("다 지우지 못했어요", "${bad}개가 남았어요. 다시 눌러 주세요.") else toast("휴대폰에서 지웠어요") }
        }
    }

    private fun drawText(s: State) {
        val tr = mode == "translate"
        val lines = Live.lines          // 끝나도 다음 녹음까지 남겨 둔다
        val orig = store.orig
        val now = if (s == State.REC) Live.open else ""
        val draft = if (s == State.REC && tr) Live.draft else ""
        show(R.id.tools, tr && lines.isNotEmpty())
        val all = listOf(lines, now, draft, tr, orig, pick, s == State.REC)
        if (all == texts) return
        texts = all
        val t = SpannableStringBuilder()
        val gray = ForegroundColorSpan(getColor(R.color.gray))
        if (tr) {
            v<Button>(R.id.orig).text = if (orig) "통역만 보기" else "원문도 보기"
            v<Button>(R.id.pick).text = pickName(lines, pick)
            // 방금 한 말의 통역이 맨 위에 크게. 임시 통역은 흐리게 있다가 그 자리에서 바뀐다. 아래로 밀면 앞에 한 말이 나온다
            if (draft.isNotEmpty()) t.put(tail(draft, 160), RelativeSizeSpan(1.5f), gray)
            if (now.isNotEmpty() && (orig || draft.isEmpty())) t.put((if (t.isEmpty()) "" else "\n") + if (orig && pick == Pick()) tail(now, 90) else "듣고 있어요…", ForegroundColorSpan(getColor(R.color.gray)))
            val rows = lines.filter { heard(it, pick, orig) }.takeLast(40)
            val one = rows.distinctBy { it.spk }.size < 2
            for (i in rows.indices.reversed()) {
                if (t.isNotEmpty()) t.append("\n\n")
                val l = if (one) rows[i].copy(who = "") else rows[i]     // 한 사람뿐이면 언어만 적는다
                t.talk(this, l, if (orig) Face.BOTH else Face.TR, if (i == rows.lastIndex) 1.5f else 1.15f, true, wait = i >= rows.lastIndex - 1 && s == State.REC)
            }
            if (rows.isEmpty() && s == State.REC) t.put((if (t.isEmpty()) "" else "\n\n") + if (lines.isEmpty()) "통역이 여기에 크게 나와요." else "여기에 보일 통역이 아직 없어요. 한국어로 한 말은 [원문도 보기]를 누르면 보여요.", ForegroundColorSpan(getColor(R.color.gray)))
        } else {
            val rows = lines.takeLast(if (s == State.REC) 4 else 40)
            rows.forEachIndexed { i, l ->
                if (i > 0) t.append("\n")
                t.talk(this, if (s == State.REC) l.copy(text = tail(l.text, 160)) else l, if (l.tr != null) Face.BOTH else Face.TEXT, 1f, i == 0 || rows[i - 1].spk != l.spk)
            }
            if (now.isNotEmpty()) t.put((if (t.isEmpty()) "" else "\n") + tail(now, 160), gray)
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

    // ---------- 시작과 권한 ----------
    private fun has(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    private fun ask() {
        if (Up.installing) return toast("새 버전을 설치하는 중이에요. 끝난 뒤 시작해 주세요.")
        val j = store.job
        if (j != null && j.state != "DONE" && (j.recId != null || net.origin != null))
            return askTo("앞 녹음을 노트북에 다 보내지 않았어요", "새로 시작하면 앞 녹음은 휴대폰에만 남아요. 아래 [휴대폰에 남은 소리 지우기]로 지울 수 있어요.", "새로 시작") { store.job = null; ask() }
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
        pick = Pick()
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
}
