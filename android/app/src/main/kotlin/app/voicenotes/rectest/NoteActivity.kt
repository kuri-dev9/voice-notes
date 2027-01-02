package app.voicenotes.rectest

import android.app.AlertDialog
import android.graphics.Typeface
import android.os.Bundle
import android.text.SpannableStringBuilder
import android.text.style.StyleSpan
import android.view.View
import android.widget.Button
import android.widget.ListView
import org.json.JSONArray
import org.json.JSONObject

/** 지난 녹음 하나: 통역, 원문, 요약을 다시 보고 휴대폰의 소리를 듣는다. 일은 모두 노트북이 한다 */
class NoteActivity : ItemPage() {
    private val id by lazy { intent.getStringExtra("id") ?: "" }
    private val rows by lazy { Rows(this) }
    private val wav get() = store.wav(id)
    private val far = { Far(net, id) }
    private val canHear get() = note?.item?.let { wav != null || it.sound && !it.busy } == true
    private lateinit var sound: Sound
    private var note: Note? = null
    private var face: Face? = null          // null이면 요약
    private var first = true
    private var pick = Pick()
    private var seen = listOf<Line>()
    private var why: String? = null

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.note)
        bars(R.id.body)
        val list = v<ListView>(R.id.items)
        list.addHeaderView(layoutInflater.inflate(R.layout.note_head, list, false), null, false)
        list.adapter = rows
        // 말을 누르면 그 자리부터 듣는다 (휴대폰에 없으면 노트북의 소리)
        list.setOnItemClickListener { _, _, i, _ -> if (face != null) seen.getOrNull(i - list.headerViewsCount)?.let { if (canHear && it.at >= 0) sound.play(wav, (it.at * 1000).toInt(), far) } }
        list.setOnItemLongClickListener { _, _, i, _ -> if (face != null) seen.getOrNull(i - list.headerViewsCount)?.let { held(it) }; true }
        v<View>(R.id.stars).setOnClickListener { stars() }
        sound = Sound(this, v(R.id.seek), v(R.id.play), "휴대폰에 저장된 소리 듣기")
        sound.stop()
        v<View>(R.id.back).setOnClickListener { finish() }
        for ((i, f) in listOf(R.id.tabTr to Face.TR, R.id.tabText to Face.TEXT, R.id.tabSum to null)) v<View>(i).setOnClickListener { face = f; draw(); list.setSelection(0) }
        v<View>(R.id.play).setOnClickListener { sound.toggle(wav, far) }
        v<View>(R.id.pick).setOnClickListener { note?.let { n -> choose(n.lines, pick) { pick = it } } }
        v<View>(R.id.more).setOnClickListener { menu() }
        v<View>(R.id.again).setOnClickListener { why = null; draw(); load() }
        v<View>(R.id.halt).setOnClickListener { act(id, "stop") }
        v<View>(R.id.make).setOnClickListener {
            val n = note ?: return@setOnClickListener
            if (n.item.deleted) act(id, "untrash") else if (n.item.status == "recorded") act(id, "transcribe") else summary(id, n.hasSummary, n.edited)
        }
        draw()
    }
    override fun onStart() { super.onStart(); load(); tick.run() }
    override fun onStop() { ui.removeCallbacks(tick); ui.removeCallbacks(later); sound.stop(); super.onStop() }

    private val tick = object : Runnable { override fun run() { sound.tick(); ui.postDelayed(this, 300) } }
    private val later = Runnable { look() }      // 글은 크므로 상태만 보다가 바뀌면 받는다

    override fun load() {
        ui.removeCallbacks(later)
        work({ Note(JSONObject(net.ask("/api/recordings/$id"))) }, { why = it; draw(); askLater() }) { got(it) }
    }
    private fun got(n: Note) {
        val made = note?.item?.status == "summarizing" && n.item.status == "done" && n.hasSummary
        note = n; why = null
        val start = first
        if (first) { first = false; face = if (intent.getStringExtra("where") == "summary" && n.hasSummary) null else if (n.hasTr) Face.TR else Face.TEXT }
        if (made) face = null       // 방금 만든 요약은 펼쳐 보인다
        draw()
        if (start) intent.getDoubleExtra("at", -1.0).let { at -> if (at >= 0 && face != null) show(n.lines.indexOfFirst { it.at == at }) }      // 찾은 말로 바로 간다
        askLater()
    }
    /** 노트북이 일하는 동안만 다시 묻는다 */
    private fun look() = work({ itemsOf(net.ask("/api/recordings")).firstOrNull { it.id == id }?.status }, { askLater() }) { if (it != null && it == note?.item?.status) askLater() else load() }
    private fun askLater() { ui.removeCallbacks(later); if (note?.item?.busy == true && front) ui.postDelayed(later, 3000) }

    override fun draw() {
        val n = note
        show(R.id.again, why != null)
        val i = n?.item
        val st = i?.status ?: ""
        val state = listOfNotNull(why, when {
            n == null -> if (why == null) "불러오는 중이에요" else null
            i!!.deleted -> "휴지통에 있는 녹음이에요."
            n.stopping -> "멈추는 중이에요"
            i.busy -> statusText(st) + "이에요." + if (st in WORK) " 앱을 닫아도 노트북이 계속해요." else ""
            st == "error" -> "글을 만들지 못했어요. ${n.error}"
            st == "recorded" -> "아직 글이 없어요. 글로 만들면 노트북이 소리를 듣고 받아써요."
            face == null && n.sumError.isNotEmpty() -> "요약을 만들지 못했어요. ${n.sumError}"
            face == null && n.hasSummary && n.stale -> "요약을 만든 뒤에 글이 바뀌었어요."
            face == null && !n.hasSummary -> "아직 요약이 없어요."
            n.lines.isEmpty() -> "받아쓴 말이 없어요."
            else -> null
        }).joinToString("\n")
        set(R.id.state, state); show(R.id.state, state.isNotEmpty())
        val color = getColor(if (n?.hasTr == true) R.color.green else R.color.blue)
        v<View>(R.id.head).setBackgroundColor(color)
        show(R.id.tabs, n != null)
        show(R.id.tabTr, n?.hasTr == true)
        v<Button>(R.id.tabText).text = if (n?.hasTr == true) "원문" else "글"
        for ((b, f) in listOf(R.id.tabTr to Face.TR, R.id.tabText to Face.TEXT, R.id.tabSum to null)) tab(v(b), face == f, color)
        set(R.id.title, i?.name() ?: "지난 녹음")
        val about = i?.note() ?: ""
        set(R.id.about, about); show(R.id.about, about.isNotEmpty())
        sound.name(if (wav != null) "휴대폰에 저장된 소리 듣기" else "노트북에 저장된 소리 듣기")
        show(R.id.play, canHear)
        show(R.id.nowav, i != null && !i.sound && wav == null)
        show(R.id.halt, n != null && !n.stopping && st in WORK)
        v<Button>(R.id.make).apply {
            text = when { i == null -> ""; i.deleted -> "되살리기"; st == "recorded" -> "글로 만들기"; n?.hasSummary == true -> "요약 다시 만들기"; else -> "요약 만들기" }
            visibility = if (n != null && i != null && !i.busy && (i.deleted || st == "recorded" || st == "done" && n.lines.isNotEmpty() && (face == null || !n.hasSummary))) View.VISIBLE else View.GONE
            isEnabled = !sending
        }
        show(R.id.more, i != null && !i.busy)
        val star = n?.lines?.count { it.star } ?: 0
        show(R.id.stars, star > 0)
        set(R.id.stars, "★ 중요 표시 ${star}곳  ▾")
        show(R.id.pick, n != null && face != null && picks(n.lines).size > 2)
        if (n == null) return
        set(R.id.pick, pickName(n.lines, pick))
        val f = face
        if (f == null) {
            seen = listOf()
            rows.all = listOf("간략" to n.brief, "상세" to n.detail).filter { it.second.isNotEmpty() }.map { (k, t) -> SpannableStringBuilder().put("$k 요약\n\n", StyleSpan(Typeface.BOLD)).put(t) }
        } else {
            seen = n.lines.filter(pick::has)
            rows.all = seen.mapIndexed { k, l ->
                val was = seen.getOrNull(k - 1)
                SpannableStringBuilder().apply { talk(this@NoteActivity, l, f, 1f, was == null || was.spk != l.spk || was.lang != l.lang, true) }
            }
        }
    }

    /** 글에서 그 줄이 보이게 민다 */
    private fun show(k: Int) {
        val l = note?.lines?.getOrNull(k) ?: return
        if (face == null) face = if (note?.hasTr == true) Face.TR else Face.TEXT
        if (!pick.has(l)) pick = Pick()
        draw()
        val list = v<ListView>(R.id.items)
        list.post { list.setSelection(seen.indexOf(l) + list.headerViewsCount) }
    }

    /** 중요 표시한 말을 골라 그 자리로 간다 */
    private fun stars() {
        val n = note ?: return
        val all = n.lines.withIndex().filter { it.value.star }
        AlertDialog.Builder(this).setTitle("중요 표시한 말").setItems(all.map { (_, l) -> fmtClock(l.at) + "  " + (l.tr ?: l.text).let { if (it.length > 60) it.take(60) + "…" else it } }.toTypedArray()) { _, i -> show(all[i].index) }.setNegativeButton("닫기", null).show()
    }

    /** 꾹 누른 말에 할 수 있는 일 */
    private fun held(l: Line) {
        val n = note ?: return
        val all = buildList<Pair<String, () -> Unit>> {
            if (l.at >= 0 && !n.item.deleted) add((if (l.star) "중요 표시 지우기" else "중요 표시") to { star(n, l) })
            add("이 말 복사" to { copy(listOfNotNull(l.tr, l.text).joinToString("\n")) })
        }
        AlertDialog.Builder(this).setItems(all.map { it.first }.toTypedArray()) { _, i -> all[i].second() }.setNegativeButton("닫기", null).show()
    }
    private fun star(n: Note, l: Line) {
        if (sending) return
        sending = true
        work({ net.ask("/api/recordings/$id/marks", "PUT", net.json(JSONObject().put("at", JSONArray(n.toggled(l))).toString())) }, { sending = false; tell("하지 못했어요", it) }) { sending = false; load() }
    }

    private fun menu() {
        val n = note ?: return
        val x = n.item
        val face = face
        menu(x, buildList<Pair<String, () -> Unit>> {
            if (x.deleted) add("완전히 지우기" to { wipe(x) { finish() } })
            else {
                add("공유하기" to { share(n) })
                add("이름 바꾸기" to { rename(x) })
                if (rows.all.isNotEmpty()) add((if (face == null) "요약 복사" else if (face == Face.TR) "통역 복사" else "글 복사") to { copy(rows.all.joinToString("\n\n")) })
                if (x.status in setOf("done", "error")) add("정확하게 다시 받아쓰기" to { redo(x) })
                add("휴지통으로 옮기기" to { toTrash(x) { finish() } })
            }
        })
    }
}
