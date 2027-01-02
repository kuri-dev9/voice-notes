package app.voicenotes.rectest

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.media.AudioAttributes
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.text.style.StyleSpan
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import okhttp3.RequestBody
import java.io.IOException
import kotlin.concurrent.thread

/** 사용자에게 그대로 보여 줄 까닭 */
class Told(m: String) : Exception(m)

/** 노트북에 묻고 답 글을 돌려준다. 안 되면 까닭을 담은 Told. 화면 스레드에서 부르지 않는다 */
fun Net.ask(path: String, method: String = "GET", body: RequestBody? = null): String {
    val login = "로그인이 풀렸어요. 첫 화면에서 비밀번호를 넣어 주세요."
    val a = auth() ?: throw Told(if (origin == null) "노트북에 연결돼 있지 않아요. 첫 화면에서 노트북 QR을 찍어 주세요." else login)
    val (code, t) = try { call(a, path, method, body ?: if (method == "POST") form() else null).use { it.code to it.body.string() } }
        catch (_: Net.Expired) { expired(a); throw Told(login) }
        catch (_: IOException) { throw Told("노트북에 연결하지 못했어요. 인터넷과 노트북의 외부 주소를 확인해 주세요.") }
    if (code in 200..299) return t
    throw Told(detailOf(t)?.takeIf { it.lowercase() != "not found" } ?: if (code == 404) "노트북에서 찾지 못했어요. 이미 지운 녹음일 수 있어요." else "노트북이 답하지 않아요. 외부 주소가 켜져 있는지 봐 주세요. ($code)")
}

/** 화면마다 같이 쓰는 것 */
abstract class Page : Activity() {
    protected val ui = Handler(Looper.getMainLooper())
    protected val store by lazy { Store(this) }
    protected val net by lazy { Net(this) }
    protected fun <T : View> v(id: Int): T = findViewById(id)
    protected fun show(id: Int, on: Boolean) { v<View>(id).visibility = if (on) View.VISIBLE else View.GONE }
    protected fun set(id: Int, t: CharSequence) { v<TextView>(id).let { if (it.text.toString() != t.toString()) it.text = t } }
    protected open fun draw() {}
    protected var front = false; private set        // 화면에 보이는 동안만 다시 묻는다
    override fun onStart() { super.onStart(); front = true }
    override fun onStop() { front = false; super.onStop() }

    /** 상태 줄, 노치, 아래 단추, 자판에 가리지 않게 */
    protected fun bars(body: Int) {
        if (Build.VERSION.SDK_INT in 30..34) window.setDecorFitsSystemWindows(false)
        else if (Build.VERSION.SDK_INT < 30) @Suppress("DEPRECATION") { window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LAYOUT_STABLE or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN }
        val pad = (12 * resources.displayMetrics.density).toInt()
        v<View>(R.id.root).setOnApplyWindowInsetsListener { _, i ->
            val r = if (Build.VERSION.SDK_INT >= 30) i.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                else @Suppress("DEPRECATION") android.graphics.Insets.of(i.systemWindowInsetLeft, i.systemWindowInsetTop, i.systemWindowInsetRight, i.systemWindowInsetBottom)
            v<View>(R.id.head).setPadding(r.left + pad, r.top + pad, r.right + pad, pad)
            v<View>(body).setPadding(r.left, 0, r.right, r.bottom)
            i
        }
    }

    /** 아래 메뉴. 첫 화면 위에 하나만 겹쳐 연다 */
    protected fun nav(here: Int) {
        for ((id, to) in listOf(R.id.navHome to null, R.id.navPast to ListActivity::class.java, R.id.navSet to SetActivity::class.java)) v<Button>(id).apply {
            isSelected = id == here
            val c = getColor(if (id == here) R.color.blue else R.color.gray)
            setTextColor(c)
            compoundDrawableTintList = ColorStateList.valueOf(c)
            setOnClickListener { if (id != here) { if (to != null) startActivity(Intent(this@Page, to)); if (here != R.id.navHome) finish() } }
        }
    }

    /** 내가 쓰는 언어를 고른다. 한국어는 늘 듣는다 */
    protected fun askLangs(done: () -> Unit) {
        val all = LANG.keys.toList()
        val on = store.langs.split(",").toMutableSet()
        AlertDialog.Builder(this).setTitle("내가 쓰는 언어").setMultiChoiceItems(LANG.values.toTypedArray(), all.map { it in on }.toBooleanArray()) { d, i, x ->
            if (i == 0) { (d as AlertDialog).listView.setItemChecked(0, true); toast("한국어는 늘 들어요.") } else if (x) on += all[i] else on -= all[i]
        }.setNegativeButton("취소", null).setPositiveButton("확인") { _, _ -> val x = langsOf(on); if (x != store.langs) { store.langs = x; done() }; draw() }.show()
    }

    protected fun appInfo() {
        try { startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))) } catch (_: Exception) { toast("설정을 열지 못했어요") }
    }

    /** 뒤에서 하고 화면에 돌려준다. 그사이 화면이 닫혔으면 버린다 */
    protected fun <T> work(f: () -> T, bad: (String) -> Unit = { tell("하지 못했어요", it) }, done: (T) -> Unit) {
        thread {
            val r = runCatching(f)
            ui.post {
                if (!isFinishing && !isDestroyed) r.fold(done) { bad((it as? Told)?.message ?: "문제가 생겼어요 (${it.javaClass.simpleName}).") }
            }
        }
    }

    protected fun field(hint: String, type: Int) = EditText(this).apply {
        this.hint = hint; inputType = type; isSingleLine = true
        importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
    }
    protected fun dialog(title: String, text: String?, e: EditText, yes: String, f: () -> Unit) {
        val m = (20 * resources.displayMetrics.density).toInt()
        val box = FrameLayout(this).apply { setPadding(m, 0, m, 0); addView(e) }
        val d = AlertDialog.Builder(this).setTitle(title).setMessage(text).setView(box).setNegativeButton("취소", null).setPositiveButton(yes) { _, _ -> f(); draw() }.create()
        d.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_VISIBLE)
        d.show()
        e.requestFocus()
    }
    protected fun askTo(title: String, text: String, yes: String, f: () -> Unit) { AlertDialog.Builder(this).setTitle(title).setMessage(text).setNegativeButton("취소", null).setPositiveButton(yes) { _, _ -> f(); draw() }.show() }
    protected fun tell(title: String, text: String) { AlertDialog.Builder(this).setTitle(title).setMessage(text).setPositiveButton("확인", null).show() }
    fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    /** 언어나 화자를 고르는 창 */
    protected fun choose(lines: List<Line>, now: Pick, f: (Pick) -> Unit) {
        val all = picks(lines)
        AlertDialog.Builder(this).setTitle("무엇을 볼까요?").setSingleChoiceItems(all.map { it.first }.toTypedArray(), all.indexOfFirst { it.second == now }) { d, i -> d.dismiss(); f(all[i].second); draw() }.setNegativeButton("취소", null).show()
    }
    /** 번역 화면에 보일 말을 고른다. 녹음 중에는 설정에 갈 수 없어 속도도 여기서 바꾼다 */
    protected fun chooseView(done: () -> Unit = {}) {
        AlertDialog.Builder(this).setTitle("무슨 말을 보여 줄까요?").setSingleChoiceItems(VIEWS.map { it.second }.toTypedArray(), store.view) { d, i -> d.dismiss(); store.view = i; draw() }
            .setNeutralButton("나오는 속도") { _, _ -> choosePace(done) }.setNegativeButton("취소", null).show()
    }
    protected fun chooseSize() {
        AlertDialog.Builder(this).setTitle("실시간 글의 크기").setSingleChoiceItems(SIZES.map { it.first }.toTypedArray(), store.size) { d, i -> d.dismiss(); store.size = i; draw() }.setNegativeButton("취소", null).show()
    }
    protected fun choosePace(done: () -> Unit = {}) {
        val all = arrayOf("차분하게: 완성된 글만 모아서 보여요. 몇 초 늦지만 덜 깜빡이고 데이터도 적게 써요", "빠르게: 말하는 도중에도 바로 보이고, 글이 자주 바뀌어요")
        AlertDialog.Builder(this).setTitle("글이 나오는 속도").setSingleChoiceItems(all, if (store.calm) 0 else 1) { d, i -> d.dismiss(); if (store.calm != (i == 0)) { store.calm = i == 0; done() }; draw() }.setNegativeButton("취소", null).show()
    }

    /**
     * 진행 중인 글. 번역이면 방금 한 말의 통역이 맨 위에 크게: 임시 통역은 흐리게 있다가 그 자리에서 바뀌고, 아래로 밀면 앞에 한 말이 나온다.
     * 녹음이면 말한 순서대로 마지막 n줄. rec: 아직 진행 중, short: 긴 말은 끝부분만. 차분하게(store.calm) 볼 때는 완성된 글만: 옛 노트북이 도중의 글을 보내도 보이지 않는다
     */
    protected fun liveText(got: List<Line>, open: String, soon: String, tr: Boolean, pick: Pick, rec: Boolean, n: Int, short: Boolean): SpannableStringBuilder {
        val t = SpannableStringBuilder()
        val calm = store.calm && rec
        val lines = if (calm && tr) settled(got) else got
        val now = if (calm) "" else open
        val draft = if (calm) "" else soon
        val more = store.view > 0       // 한국어로 한 말도
        val orig = store.view == 2
        fun gray() = ForegroundColorSpan(getColor(R.color.gray))
        if (!tr) {
            val rows = lines.takeLast(n)
            rows.forEachIndexed { i, l ->
                if (i > 0) t.append("\n")
                t.talk(this, if (short) l.copy(text = tail(l.text, 160)) else l, if (l.tr != null) Face.BOTH else Face.TEXT, 1f, i == 0 || rows[i - 1].spk != l.spk)
            }
            if (now.isNotEmpty()) t.put((if (t.isEmpty()) "" else "\n") + tail(now, 160), gray())
            return t
        }
        if (draft.isNotEmpty()) t.put(tail(draft, 160), RelativeSizeSpan(1.5f), gray())
        if (now.isNotEmpty() && (orig || draft.isEmpty())) t.put((if (t.isEmpty()) "" else "\n") + if (orig && pick == Pick()) tail(now, 90) else "듣고 있어요…", gray())
        val rows = lines.filter { heard(it, pick, more) }.takeLast(40)
        val one = rows.distinctBy { it.spk }.size < 2
        for (i in rows.indices.reversed()) {
            if (t.isNotEmpty()) t.append("\n\n")
            val l = if (one) rows[i].copy(who = "") else rows[i]     // 한 사람뿐이면 언어만 적는다
            t.talk(this, l, if (orig) Face.BOTH else Face.TR, if (i == rows.lastIndex) 1.5f else 1.15f, true, wait = i >= rows.lastIndex - 1 && rec)
        }
        if (rows.isEmpty() && rec) t.put((if (t.isEmpty()) "" else "\n\n") + if (lines.isEmpty()) "통역이 여기에 크게 나와요." else "여기에 보일 통역이 아직 없어요. 한국어로 한 말은 [보기]를 눌러 바꾸면 보여요.", gray())
        return t
    }

    protected fun pickName(lines: List<Line>, now: Pick) = (picks(lines).firstOrNull { it.second == now }?.first ?: "골라 보기") + "  ▾"

    protected fun copy(t: String) {
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Voice Notes", t))
        if (Build.VERSION.SDK_INT < 33) toast("복사했어요")      // 13부터는 시스템이 알려 준다
    }

    /** 다른 앱으로 글을 보낸다. 어디로 보낼지는 사용자가 고른다. 파일은 만들지 않는다 */
    protected fun share(title: String, t: String) {
        if (t.length > 200_000) return tell("한 번에 보내기에는 글이 너무 길어요", "요약을 공유하거나, 노트북 화면에서 파일로 내보내 주세요.")
        startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_SUBJECT, title).putExtra(Intent.EXTRA_TEXT, t), "공유하기"))
    }

    protected fun tab(b: Button, on: Boolean, color: Int) {
        b.isSelected = on
        if (on) b.setBackgroundResource(R.drawable.tab_on) else b.setBackgroundColor(Color.TRANSPARENT)
        b.setTextColor(if (on) color else Color.WHITE)
    }
}

enum class Face { TR, BOTH, TEXT }      // 통역만 · 통역과 원문 · 원문만
private val WHO = intArrayOf(0xFF0B5CAD.toInt(), 0xFF9A3B00.toInt(), 0xFF6B2FA0.toInt(), 0xFF0B7552.toInt(), 0xFFA0264B.toInt(), 0xFF5B5300.toInt())

fun SpannableStringBuilder.put(x: String, vararg span: Any): SpannableStringBuilder {
    val a = length
    append(x)
    span.forEach { setSpan(it, a, length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE) }
    return this
}

/** 말 한 줄: 작은 이름표(화자 · 언어) 아래에 글. 통역이 없는 한국어는 말 그대로가 통역이다. wait: 통역을 기다리는 말, clock: 끝난 녹음 */
fun SpannableStringBuilder.talk(c: Context, l: Line, face: Face, big: Float, label: Boolean, clock: Boolean = false, wait: Boolean = false) {
    val gray = c.getColor(R.color.gray)
    val head = listOf(if (clock && l.at >= 0) fmtClock(l.at) else "", l.who, langName(l.lang)).filter { it.isNotEmpty() }.joinToString(" · ")
    if (l.star) put(if (label && head.isNotEmpty()) "★ " else "★ 중요\n", RelativeSizeSpan(.8f), StyleSpan(Typeface.BOLD), ForegroundColorSpan(c.getColor(R.color.star)))
    if (label && head.isNotEmpty()) put(head + "\n", RelativeSizeSpan(.8f), StyleSpan(Typeface.BOLD), ForegroundColorSpan(if (l.spk > 0) WHO[(l.spk - 1) % WHO.size] else gray))
    val miss = face != Face.TEXT && l.tr == null && (l.lang ?: "ko") != "ko"      // 통역이 아직 없거나 못 한 외국어: 통역처럼 보이지 않게 흐리게
    val main = if (face == Face.TEXT) l.text else l.tr ?: if (miss && wait) "통역하는 중…" else l.text + if (miss && clock) " (통역 없음)" else ""
    put(main, *listOfNotNull(RelativeSizeSpan(big), if (miss || l.soft && face != Face.TEXT) ForegroundColorSpan(gray) else null).toTypedArray())
    if (face == Face.BOTH && (l.tr != null || miss && wait)) put("\n" + l.text, ForegroundColorSpan(gray))
}

/** 노트북에 있는 녹음의 소리. 전체를 받지 않고 듣는 곳만 4초씩 받고, 다음 것을 미리 받아 둔다. 휴대폰에는 남기지 않는다 */
class Far(private val net: Net, id: String) : MediaDataSource() {
    private val path = "/api/recordings/$id/audio?whole=1"
    private val parts = object : LinkedHashMap<Long, ByteArray>() { override fun removeEldestEntry(e: Map.Entry<Long, ByteArray>) = size > 4 }
    private var all = -1L
    @Volatile private var shut = false
    @Volatile var why: String? = null; private set     // 못 받은 까닭

    @Synchronized private fun part(i: Long): ByteArray = parts[i] ?: run {
        if (shut) throw IOException("닫음")
        val a = net.auth() ?: throw IOException("로그인").also { why = "로그인이 풀렸어요. 첫 화면에서 비밀번호를 넣어 주세요." }
        try {
            net.call(a, path, range = "bytes=${i * PART}-${(i + 1) * PART - 1}").use { r ->
                if (r.code != 206) { why = detailOf(r.peekBody(2000).string()) ?: "노트북이 소리를 주지 않아요. (${r.code})"; throw IOException("답 ${r.code}") }
                all = r.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull() ?: throw IOException("길이")
                r.body.bytes()
            }
        } catch (e: IOException) {
            if (e is Net.Expired) net.expired(a)
            if (why == null) why = if (e is Net.Expired) "로그인이 풀렸어요. 첫 화면에서 비밀번호를 넣어 주세요." else "소리를 받지 못했어요. 인터넷과 노트북의 외부 주소를 확인해 주세요."
            throw e
        }
    }.also { parts[i] = it }

    override fun getSize(): Long { if (all < 0) part(0); return all }
    override fun readAt(at: Long, b: ByteArray, off: Int, n: Int): Int {
        if (n == 0) return 0
        if (at >= getSize()) return -1
        val i = at / PART
        val p = part(i)
        val from = (at - i * PART).toInt()
        val k = minOf(n, p.size - from)
        if (k <= 0) return -1
        System.arraycopy(p, from, b, off, k)
        if ((i + 1) * PART < all && from > PART / 4 && next != i + 1) { next = i + 1; thread { try { part(i + 1) } catch (_: IOException) { } } }
        return k
    }
    private var next = -1L
    override fun close() { shut = true }
    private companion object { const val PART = 128L * 1024 }
}

/** 소리 듣기: 휴대폰에 있으면 그것을, 없으면 노트북의 것을 */
class Sound(private val page: Page, private val bar: SeekBar, private val button: Button, private var label: String) {
    private var p: MediaPlayer? = null
    private var ready = false
    private var net: Far? = null
    private var left = 0        // 멈춘 자리
    init {
        bar.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(s: SeekBar, at: Int, user: Boolean) { if (user && ready) p?.seekTo(at) }
            override fun onStartTrackingTouch(s: SeekBar) {}
            override fun onStopTrackingTouch(s: SeekBar) {}
        })
    }
    fun name(x: String) { label = x; if (p == null && button.text.toString() != x) button.text = x }
    fun toggle(uri: Uri?, far: () -> Far? = { null }) { if (p != null) stop() else play(uri, left, far) }
    fun play(uri: Uri?, at: Int, far: () -> Far? = { null }) {
        if (Live.state == State.REC) return page.toast("녹음하는 동안에는 들을 수 없어요. 소리가 녹음에 섞여요.")
        left = at
        p?.let { if (ready) { it.seekTo(at); bar.progress = at; it.start() }; return }
        val src = if (uri == null) far() ?: return else null
        val x = MediaPlayer()
        try {
            x.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            x.setOnCompletionListener { reset() }
            x.setOnErrorListener { m, _, _ -> if (m === p) { if (ready) left = bar.progress; ready = false; stop(); page.toast(src?.why ?: "소리를 열지 못했어요. 지웠거나 옮겼을 수 있어요.") }; true }
            x.setOnPreparedListener { m ->
                if (m === p) {
                    ready = true
                    bar.max = m.duration
                    if (left > 0) m.seekTo(left)
                    bar.progress = left
                    bar.visibility = View.VISIBLE
                    button.text = "멈추기"
                    m.start()
                }
            }
            if (src != null) x.setDataSource(src) else x.setDataSource(page, uri!!)
            p = x
            net = src
            button.text = "소리를 불러오는 중"
            x.prepareAsync()
        } catch (_: Exception) { p = null; x.release(); button.text = label; page.toast("소리를 열지 못했어요. 지웠거나 옮겼을 수 있어요.") }
    }
    fun tick() { p?.let { if (ready && it.isPlaying) bar.progress = it.currentPosition } }
    fun reset() { stop(); left = 0 }
    fun stop() {
        val x = p
        if (x != null && ready) left = x.currentPosition
        p = null
        ready = false
        net?.close()
        net = null
        // 노트북의 소리를 받는 중이면 놓아주기가 그 답을 기다린다: 화면이 멈추지 않게 뒤에서 한다
        if (x != null) thread { try { x.release() } catch (_: Exception) { } }
        bar.visibility = View.GONE
        button.text = label
    }
}
