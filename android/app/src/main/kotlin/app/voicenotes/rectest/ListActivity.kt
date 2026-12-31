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
    private var why: String? = null         // 못 읽은 까닭

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.list)
        bars(R.id.body)
        trash = b?.getBoolean("trash") ?: false
        v<View>(R.id.back).setOnClickListener { if (trash) { trash = false; draw() } else finish() }
        v<View>(R.id.again).setOnClickListener { why = null; draw(); load() }
        v<View>(R.id.bin).setOnClickListener { trash = !trash; draw() }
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
    private fun shown() = (all ?: listOf()).filter { it.deleted == trash }

    override fun draw() {
        val gray = getColor(R.color.gray)
        set(R.id.title, if (trash) "휴지통" else "지난 녹음")
        val x = shown()
        rows.all = x.map { SpannableStringBuilder().put(it.name(), StyleSpan(Typeface.BOLD)).put("\n" + it.note(), RelativeSizeSpan(.85f), ForegroundColorSpan(gray)) }
        val msg = why ?: if (all == null) "불러오는 중이에요" else if (x.isNotEmpty()) "" else if (trash) "휴지통이 비어 있어요." else "아직 녹음이 없어요."
        set(R.id.note, msg); show(R.id.note, msg.isNotEmpty())
        show(R.id.again, why != null)
        val n = (all ?: listOf()).count { it.deleted }
        v<Button>(R.id.bin).text = if (trash) "지난 녹음으로 돌아가기" else "휴지통 ($n)"
        show(R.id.bin, all != null)
    }
}
