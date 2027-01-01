package app.voicenotes.rectest

import android.content.Intent
import android.graphics.Typeface
import android.os.Bundle
import android.text.SpannableStringBuilder
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.text.style.StyleSpan
import android.view.View
import android.view.ViewGroup
import android.widget.BaseAdapter
import android.widget.Button
import android.widget.ListView
import android.widget.TextView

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
class ListActivity : Page() {
    private val rows by lazy { Rows(this) }
    private var all: List<Item>? = null
    private var trash = false
    private var wiping = false              // 휴지통을 비우는 중
    private var why: String? = null         // 못 읽은 까닭

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.list)
        bars(R.id.body)
        nav(R.id.navPast)
        trash = b?.getBoolean("trash") ?: false
        v<View>(R.id.back).setOnClickListener { if (trash) { trash = false; draw() } else finish() }
        v<View>(R.id.again).setOnClickListener { why = null; draw(); load() }
        v<View>(R.id.bin).setOnClickListener { trash = !trash; draw() }
        v<View>(R.id.empty).setOnClickListener { empty() }
        v<ListView>(R.id.items).apply {
            adapter = rows
            setOnItemClickListener { _, _, i, _ -> shown().getOrNull(i)?.let { startActivity(Intent(this@ListActivity, NoteActivity::class.java).putExtra("id", it.id)) } }
        }
        draw()
    }
    override fun onSaveInstanceState(b: Bundle) { super.onSaveInstanceState(b); b.putBoolean("trash", trash) }
    override fun onStart() { super.onStart(); load() }
    override fun onStop() { ui.removeCallbacks(later); super.onStop() }

    private val later = Runnable { load() }
    private fun load() {
        ui.removeCallbacks(later)
        work({ itemsOf(net.ask("/api/recordings")) }, { why = it; draw() }) {
            all = it; why = null
            draw()
            ui.removeCallbacks(later)
            if (it.any { x -> x.busy } && front) ui.postDelayed(later, 5000)
        }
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
    private fun shown() = (all ?: listOf()).filter { it.deleted == trash }

    override fun draw() {
        val gray = getColor(R.color.gray)
        set(R.id.title, if (trash) "휴지통" else "지난 녹음")
        val x = shown()
        rows.all = x.map { SpannableStringBuilder().put(it.name(), StyleSpan(Typeface.BOLD)).put("\n" + it.note(), RelativeSizeSpan(.85f), ForegroundColorSpan(gray)) }
        val msg = why ?: if (all == null) "불러오는 중이에요" else if (x.isNotEmpty()) "" else if (trash) "휴지통이 비어 있어요." else "아직 녹음이 없어요."
        set(R.id.note, msg); show(R.id.note, msg.isNotEmpty())
        show(R.id.again, why != null)
        show(R.id.empty, trash && why == null && x.any { !it.busy })
        v<Button>(R.id.empty).apply { isEnabled = !wiping; text = if (wiping) "지우는 중" else "휴지통 비우기" }
        val n = (all ?: listOf()).count { it.deleted }
        v<Button>(R.id.bin).text = if (trash) "지난 녹음으로 돌아가기" else "휴지통 ($n)"
        show(R.id.bin, all != null)
    }
}
