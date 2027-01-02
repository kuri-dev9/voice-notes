package app.voicenotes.rectest

import android.content.Intent
import android.graphics.Typeface
import android.os.Bundle
import android.text.Editable
import android.text.SpannableStringBuilder
import android.text.TextWatcher
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.text.style.StyleSpan
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.InputMethodManager
import android.widget.BaseAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.ListView
import android.widget.TextView
import org.json.JSONObject
import java.net.URLEncoder

/** 줄마다 글 하나인 목록 */
class Rows(private val page: Page) : BaseAdapter() {
    var all = listOf<CharSequence>()
        set(x) { if (x.map { it.toString() } != field.map { it.toString() }) { field = x; notifyDataSetChanged() } }
    override fun getCount() = all.size
    override fun getItem(i: Int) = all[i]
    override fun getItemId(i: Int) = i.toLong()
    override fun getView(i: Int, w: View?, g: ViewGroup): View = ((w ?: page.layoutInflater.inflate(R.layout.row, g, false)) as TextView).apply { text = all[i] }
}

/** 노트북에 있는 지난 녹음과 휴지통 */
class ListActivity : ItemPage() {
    private val rows by lazy { Rows(this) }
    private var all: List<Item>? = null
    private var trash = false
    private var wiping = false              // 휴지통을 비우는 중
    private var why: String? = null         // 못 읽은 까닭
    private var q = ""                      // 찾는 말
    private var hits: List<Hit>? = null     // 찾은 것. 찾는 중이면 null
    private var lost: String? = null        // 찾지 못한 까닭

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.list)
        bars(R.id.nav)
        nav(R.id.navPast)
        trash = b?.getBoolean("trash") ?: false
        v<View>(R.id.back).setOnClickListener { if (trash) { trash = false; draw() } else finish() }
        v<View>(R.id.again).setOnClickListener { why = null; draw(); load() }
        v<View>(R.id.bin).setOnClickListener { trash = !trash; draw() }
        v<View>(R.id.empty).setOnClickListener { empty() }
        v<ListView>(R.id.items).apply {
            adapter = rows
            setOnItemClickListener { _, _, i, _ -> shown().getOrNull(i)?.let { x ->
                val h = if (q.isEmpty()) null else hits?.firstOrNull { it.id == x.id }
                startActivity(Intent(this@ListActivity, NoteActivity::class.java).putExtra("id", x.id).putExtra("at", h?.at ?: -1.0).putExtra("where", h?.where))
            } }
            setOnItemLongClickListener { _, _, i, _ -> shown().getOrNull(i)?.let { hold(it) }; true }
        }
        v<EditText>(R.id.find).apply {
            addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: Editable) {
                    val x = s.toString().trim()
                    if (x == q) return
                    q = x; hits = null; lost = null
                    ui.removeCallbacks(seek)
                    if (x.isNotEmpty()) ui.postDelayed(seek, 400)       // 글자를 치는 동안에는 묻지 않는다
                    this@ListActivity.draw()
                }
            })
            setOnEditorActionListener { _, _, _ -> getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(windowToken, 0); true }
        }
        v<View>(R.id.clear).setOnClickListener { v<EditText>(R.id.find).setText("") }
        draw()
    }
    private val seek = Runnable {
        val x = q
        if (x.isNotEmpty()) work({ hitsOf(net.ask("/api/search?q=" + URLEncoder.encode(x, "UTF-8"))) }, { if (x == q) { lost = it; draw() } }) { if (x == q) { hits = it; draw() } }
    }
    override fun onSaveInstanceState(b: Bundle) { super.onSaveInstanceState(b); b.putBoolean("trash", trash) }
    override fun onStart() { super.onStart(); load(); if (q.isNotEmpty()) seek.run() }
    override fun onStop() { ui.removeCallbacks(later); ui.removeCallbacks(seek); super.onStop() }

    private val later = Runnable { load() }
    override fun load() {
        ui.removeCallbacks(later)
        work({ itemsOf(net.ask("/api/recordings")) }, { why = it; draw() }) {
            all = it; why = null
            draw()
            ui.removeCallbacks(later)
            if (it.any { x -> x.busy } && front) ui.postDelayed(later, 5000)
        }
    }
    /** 꾹 누른 녹음에 할 수 있는 일 */
    private fun hold(x: Item) {
        store.held = true
        draw()
        if (x.busy && x.status !in WORK) return toast("지금 ${statusText(x.status)}이에요. 끝난 뒤에 눌러 주세요.")
        menu(x, buildList<Pair<String, () -> Unit>> {
            if (x.busy) add("멈추기" to { act(x.id, "stop") })
            else if (x.deleted) {
                add("되살리기" to { act(x.id, "untrash", done = { toast("지난 녹음으로 되살렸어요") }) })
                add("완전히 지우기" to { wipe(x) { load() } })
            } else {
                add("공유하기" to { work({ Note(JSONObject(net.ask("/api/recordings/${x.id}"))) }) { share(it) } })
                add("이름 바꾸기" to { rename(x) })
                if (x.status == "recorded") add("글로 만들기" to { act(x.id, "transcribe") })
                if (x.status == "done") add("요약 만들기" to { summary(x.id, null, false) })
                if (x.status in setOf("done", "error")) add("정확하게 다시 받아쓰기" to { redo(x) })
                add("휴지통으로 옮기기" to { toTrash(x) {} })
            }
        })
    }

    /** 휴지통의 녹음을 모두 완전히 지운다 */
    private fun empty() {
        val x = (all ?: listOf()).filter { it.deleted && !it.busy }
        if (x.isEmpty() || wiping) return
        askTo("휴지통을 비울까요?", "녹음 ${x.size}개의 소리, 글, 통역, 요약이 노트북에서 모두 지워지고 되돌릴 수 없어요.", "모두 지우기") {
            wiping = true
            work({ x.count { try { net.ask("/api/recordings/${it.id}", "DELETE"); false } catch (_: Told) { true } } }, { wiping = false; tell("비우지 못했어요", it); load() }) { bad ->
                wiping = false
                if (bad > 0) tell("다 지우지 못했어요", "${bad}개가 남았어요. 연결을 확인하고 다시 눌러 주세요.") else toast("휴지통을 비웠어요")
                load()
            }
        }
    }
    private fun shown(): List<Item> {
        val x = (all ?: listOf()).filter { it.deleted == trash }
        if (trash || q.isEmpty()) return x
        val by = x.associateBy { it.id }
        return (hits ?: listOf()).mapNotNull { by[it.id] }
    }

    override fun draw() {
        val gray = getColor(R.color.gray)
        set(R.id.title, if (trash) "휴지통" else "지난 녹음")
        val x = shown()
        val seeking = !trash && q.isNotEmpty()
        val found = if (seeking) (hits ?: listOf()).associateBy { it.id } else mapOf()
        rows.all = x.map {
            val more = found[it.id]?.line() ?: it.brief.replace('\n', ' ').let { b -> if (b.length > 80) b.take(80) + "…" else b }      // 평소에는 짧은 요약, 찾을 때는 찾은 곳
            SpannableStringBuilder().put(it.name(), StyleSpan(Typeface.BOLD)).put("\n" + it.note(), RelativeSizeSpan(.85f), ForegroundColorSpan(gray)).apply { if (more.isNotEmpty()) put("\n" + more, RelativeSizeSpan(.85f)) }
        }
        show(R.id.findBar, !trash && why == null && (all ?: listOf()).any { !it.deleted })
        show(R.id.clear, q.isNotEmpty())
        val msg = why ?: if (all == null) "불러오는 중이에요" else if (x.isNotEmpty()) "" else if (seeking) (lost ?: if (hits == null) "찾는 중이에요" else "찾은 녹음이 없어요.") else if (trash) "휴지통이 비어 있어요." else "아직 녹음이 없어요."
        set(R.id.note, msg); show(R.id.note, msg.isNotEmpty())
        show(R.id.again, why != null)
        show(R.id.tip, x.isNotEmpty() && why == null && !store.held && !seeking)
        show(R.id.empty, trash && why == null && x.any { !it.busy })
        v<Button>(R.id.empty).apply { isEnabled = !wiping; text = if (wiping) "지우는 중" else "휴지통 비우기" }
        val n = (all ?: listOf()).count { it.deleted }
        v<Button>(R.id.bin).text = if (trash) "지난 녹음으로 돌아가기" else "휴지통 ($n)"
        show(R.id.bin, all != null)
    }
}
