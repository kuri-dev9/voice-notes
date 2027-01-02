package app.voicenotes.rectest

import android.content.Intent
import android.os.Bundle
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.ScrollView
import android.widget.TextView
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject

/** 다른 기기에서 진행 중인 녹음을 보기만 한다 (/ws/watch). 녹음에는 아무것도 보내지 않고, 받은 글은 휴대폰에 저장하지 않는다 */
class WatchActivity : Page() {
    private enum class End { OVER, FULL, LOGIN }
    private val id by lazy { intent.getStringExtra("id") ?: "" }
    private var name = ""
    private var ws: WebSocket? = null
    private var lines = Lines()
    private var rows = listOf<Line>()
    private var st: JSONObject? = null       // 마지막으로 받은 상태. 한 번도 붙지 못했으면 null
    private var on = false                   // 지금 붙어 있다
    private var sec = 0
    private var tries = 0
    private var end: End? = null
    private var max = 0
    private var pick = Pick()
    private var texts: Any? = null

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.watch)
        bars(R.id.body)
        name = intent.getStringExtra("title") ?: ""
        v<View>(R.id.back).setOnClickListener { finish() }
        v<View>(R.id.orig).setOnClickListener { chooseView { if (end == null) join() } }
        v<View>(R.id.pick).setOnClickListener { choose(rows, pick) { pick = it } }
        v<View>(R.id.size).setOnClickListener { chooseSize() }
        v<View>(R.id.next).setOnClickListener {
            if (end == End.FULL) { end = null; tries = 0; join() }
            else { startActivity(Intent(this, NoteActivity::class.java).putExtra("id", id)); finish() }
        }
    }
    override fun onStart() { super.onStart(); if (end == null) { tries = 0; join() } else draw() }
    override fun onStop() { ui.removeCallbacks(again); leave(); super.onStop() }      // 보지 않는 동안에는 받지 않는다. 다시 열면 처음부터 온다

    private val again = Runnable { join() }
    private fun leave() { val w = ws; ws = null; on = false; w?.cancel() }

    private fun join() {
        ui.removeCallbacks(again)
        leave()
        val a = net.auth() ?: return stop(End.LOGIN)
        ws = Net.http.newWebSocket(net.request(a.origin, "/ws/watch/$id" + if (store.calm) "?calm=1" else "", a).build(), object : WebSocketListener() {
            private fun mine(w: WebSocket, f: () -> Unit) { ui.post { if (ws === w) f() } }      // 앞 연결에서 늦게 온 것은 버린다
            override fun onMessage(webSocket: WebSocket, text: String) { val m = JSONObject(text); mine(webSocket) { got(m) } }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(1000, null); mine(webSocket) { lost(0) } }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { val c = response?.code ?: 0; mine(webSocket) { lost(c) } }
        })
        draw()
    }

    private fun got(m: JSONObject) {
        when (m.optString("type")) {
            "hello" -> { on = true; tries = 0; lines = Lines(); sec = m.optInt("seconds"); str(m, "title").let { if (it.isNotEmpty()) name = it }; st = m; text(m) }
            "update" -> { if (m.optInt("from") > lines.size) { leave(); return lost(0) }; text(m) }      // 빠진 줄이 있다: 처음부터 다시 받는다
            "status" -> st = m
            "time" -> sec = m.optInt("seconds")
            "full" -> { max = m.optInt("max"); return stop(End.FULL) }
            "final" -> { if (m.has("lines")) text(JSONObject().put("from", 0).put("lines", m.getJSONArray("lines"))); return stop(End.OVER) }
            "gone" -> return stop(End.OVER)
        }
        draw()
    }
    private fun text(m: JSONObject) { lines.update(m); rows = lines.last(100) }

    private fun lost(code: Int) {
        leave()
        draw()
        // 로그인이 풀려서인지 본다. 풀렸으면 ask가 저장한 로그인을 지운다
        if (code == 401 || code == 403) work({ net.ask("/api/live") }, { if (net.auth() == null) stop(End.LOGIN) else later() }) { later() } else later()
    }
    private fun later() { ui.removeCallbacks(again); if (front && end == null) ui.postDelayed(again, (500L shl tries.coerceAtMost(4)).coerceAtMost(5000)); tries++ }
    private fun stop(e: End) { end = e; ui.removeCallbacks(again); leave(); draw() }

    override fun draw() {
        val s = st
        val tr = s != null && str(s, "mode") == "translate"
        val live = end == null
        if (live) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)      // 들고 보는 동안 꺼지지 않게
        v<View>(R.id.head).setBackgroundColor(getColor(if (tr) R.color.green else R.color.blue))
        set(R.id.title, name.ifEmpty { "함께 보기" })
        set(R.id.now, when (end) {
            End.OVER -> "녹음이 끝났어요."
            End.FULL -> "이미 ${max}대에서 보고 있어요. 다른 기기에서 보기를 닫고 다시 눌러 주세요."
            End.LOGIN -> "로그인이 풀렸어요. 첫 화면에서 비밀번호를 넣어 주세요."
            null -> if (s == null) "연결하고 있어요" else fmtClock(sec.toDouble()) + " · " + if (on) watchState(s) else "연결이 끊겨 다시 잇고 있어요"
        })
        show(R.id.next, end == End.OVER || end == End.FULL)
        set(R.id.next, if (end == End.FULL) "다시 해 보기" else "글과 통역 보기")
        show(R.id.tools, tr && rows.isNotEmpty())
        val now = if (live) lines.open else ""
        val draft = if (live && tr) lines.draft else ""
        val all = listOf(rows, now, draft, tr, store.view, store.calm, store.size, pick, live, s == null)
        if (all == texts) return
        texts = all
        v<Button>(R.id.orig).text = "보기: ${VIEWS[store.view].first}  ▾"
        v<Button>(R.id.pick).text = pickName(rows, pick)
        val t: CharSequence = if (s == null) "" else liveText(rows, now, draft, tr, pick, live, 100, false).ifEmpty { if (live) "말하면 여기에 글이 나와요." else "" }
        // 녹음은 새 말이 아래에 붙는다: 맨 아래를 보고 있을 때만 따라 내려간다
        val sc = v<ScrollView>(R.id.scroll)
        val follow = !tr && !sc.canScrollVertically(1)
        v<TextView>(R.id.text).apply { text = t; textSize = 17f * SIZES[store.size].second }
        show(R.id.text, t.isNotEmpty())
        if (follow) sc.post { sc.scrollTo(0, sc.getChildAt(0).height) }
    }
}
