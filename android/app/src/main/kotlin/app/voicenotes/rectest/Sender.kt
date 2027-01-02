package app.voicenotes.rectest

import android.os.SystemClock
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

enum class Link { OFF, CONNECTING, ON, WAITING, LOGIN, GONE }

/** 보낼 녹음 하나. state: ACTIVE 보내는 중 · GONE 서버가 앞부분만 받고 마무리함 · UNSENT 하나도 못 보냄 · DONE */
class Job(val uri: String, val name: String, @Volatile var mode: String, @Volatile var langs: String) {
    @Volatile var recId: String? = null
    @Volatile var one = false               // 한 명만 말한다
    @Volatile var acked = 0L                // 서버가 받은 바이트
    @Volatile var size = 0L                 // 녹음 전체 (끝난 뒤)
    @Volatile var state = "ACTIVE"
    @Volatile var upload: String? = null    // 파일로 올리던 것
    @Volatile var marks = listOf<Double>()  // 중요 표시 (녹음 시작부터의 초)
    @Volatile var closing = false           // 올리기 마무리를 부탁했는데 답을 못 받았다: 다시 올려 둘로 만들지 않는다
    fun json() = JSONObject().put("uri", uri).put("name", name).put("mode", mode).put("langs", langs).put("one", one).put("rec", recId).put("acked", acked).put("size", size)
        .put("state", state).put("upload", upload).put("closing", closing).put("marks", JSONArray(marks)).toString()
    companion object {
        fun of(s: String) = JSONObject(s).let { o ->
            Job(o.getString("uri"), o.getString("name"), o.getString("mode"), o.getString("langs")).apply {
                one = o.optBoolean("one")
                recId = o.optString("rec").ifEmpty { null }; acked = o.optLong("acked"); size = o.optLong("size"); state = o.getString("state"); upload = o.optString("upload").ifEmpty { null }; closing = o.optBoolean("closing"); marks = numbers(o.optJSONArray("marks"))
            }
        }
    }
}

/**
 * 휴대폰에 저장된 파일에서 읽어 /ws/stream으로 보낸다. 녹음과는 따로 도는 스레드라 막히거나 실패해도 녹음은 모른다.
 * 끊기면 서버가 받았다고 답한 자리(received)부터 다시 보낸다.
 */
class Sender(private val net: Net, private val job: Job, private val read: (Long, ByteArray) -> Int, private val size: () -> Long, private val ended: () -> Boolean,
             private val save: () -> Unit, private val calm: () -> Boolean, private val on: (Link) -> Unit, private val log: (String) -> Unit) {
    private class Want(val seq: Int, val text: String)
    private enum class End { DONE, GONE, LOGIN, RETRY }
    private val bell = Object()
    @Volatile private var quit = false
    @Volatile private var redo = false      // 네트워크가 바뀌었다: 새로 붙는다
    @Volatile private var want: Want? = null
    @Volatile private var plain = false     // 노트북이 줄인 소리를 풀지 못했다: 이 녹음은 PCM으로 보낸다 (같은 덩이로 끊기기를 되풀이하지 않게)
    private var seq = 0
    private var stopped = false             // 다 보내고 중지까지 알렸다
    var cuts = 0; private set
    var raw = 0L; private set               // 보낸 소리(바이트)와 줄여서 실제로 보낸 것
    var wire = 0L; private set
    var odd = 0; private set                // 보낸 것보다 많이 받았다는 답 (있으면 안 된다)

    fun giveUp() { quit = true; ring() }
    fun retryNow() { redo = true; ring() }
    fun ring() = synchronized(bell) { bell.notifyAll() }
    private fun nap(ms: Long) = synchronized(bell) { if (ms > 0 && !quit) bell.wait(ms) }

    fun change(mode: String, langs: String, at: Double) {
        want = Want(++seq, JSONObject().put("type", "mode").put("mode", mode).put("langs", langs).put("seq", seq).put("at", at).put("glossary_on", true).toString())
    }

    /** 끝날 때까지 돈다. 결과는 job.state */
    fun run() {
        var fails = 0
        var endAt = 0L
        var was: Link? = null
        fun show(l: Link) { if (l != was) { was = l; on(l) } }
        while (!quit) {
            if (ended()) {
                val now = SystemClock.elapsedRealtime()
                if (endAt == 0L) endAt = now
                if (now - endAt > LIMIT || size() == 0L) break
            }
            val a = net.auth()
            if (a == null) {
                show(if (net.origin == null) Link.OFF else Link.LOGIN)
                if (ended() && net.origin == null) break
                nap(1000)
                continue
            }
            show(if (fails == 0 && job.recId == null) Link.CONNECTING else Link.WAITING)
            redo = false
            val r = try { once(a) { fails = 0; show(Link.ON) } } catch (e: Exception) { if (e is Net.Expired) End.LOGIN else End.RETRY }
            save()
            when (r) {
                End.DONE -> { job.state = "DONE"; save(); return }
                End.GONE -> { job.state = "GONE"; save(); show(Link.GONE); log("노트북이 이 녹음을 먼저 마무리함 (받은 소리 ${fmtClock(job.acked / 2.0 / RATE)})"); return }
                End.LOGIN -> { net.expired(a); log("로그인이 풀림") }
                End.RETRY -> { if (was == Link.ON) { cuts++; log("연결 끊김") }; show(Link.WAITING); fails++; if (!redo) nap(retryWait(fails)) }
            }
        }
        if (job.recId == null) { job.state = "UNSENT"; save() }
    }

    private fun once(a: Auth, opened: () -> Unit): End {
        val ev = LinkedBlockingQueue<Any>()
        var slow = calm()           // 글을 모아서 받기로 한 것. 모르는 노트북은 그냥 자주 보낸다
        // pack=1: 소리를 그대로 두고 줄여 보낼 수 있는지 묻는다. 모르는 노트북은 답에 pack이 없고, 그러면 PCM으로 보낸다
        val path = (job.recId?.let { "/ws/stream?resume=$it" } ?: startPath(job.mode, job.langs, job.one)) + (if (plain) "" else "&pack=1") + if (slow) "&calm=1" else ""
        val ws = Net.http.newWebSocket(net.request(a.origin, path, a).build(), object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) { ev.put(text) }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { if (code == PACK_BAD) { plain = true; log("노트북이 줄인 소리를 풀지 못해 그대로 보냄") }; webSocket.close(1000, null); ev.put(END) }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { ev.put(END) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { ev.put(response?.code ?: END) }
        })
        try {
            val lines = Lines()
            val born = SystemClock.elapsedRealtime()
            var open = false
            var sent = 0L
            var packed = false
            var told = -1               // 이 연결에서 알린 전환
            var stars = listOf<Double>()    // 이 연결에서 알린 중요 표시
            var stopAt = 0L
            val buf = ByteArray(CHUNK)
            while (true) {
                if (quit) return End.RETRY
                if (redo && stopAt == 0L) return End.RETRY
                var e = ev.poll(if (open) 100 else 500, TimeUnit.MILLISECONDS)
                while (e != null) {
                    if (e === END) return if (stopAt > 0) check(a) else End.RETRY
                    if (e is Int) return if (e == 401 || e == 403) { net.call(a, "/api/stream/x").close(); End.RETRY } else End.RETRY    // 풀렸으면 Expired
                    val m = JSONObject(e as String)
                    when (m.optString("type")) {
                        "session" -> {
                            val got = m.getLong("received") * 2
                            if (got > size()) { log("노트북이 휴대폰보다 많이 가지고 있음"); return End.GONE }
                            job.recId = m.getString("id"); job.acked = got; sent = got; open = true; packed = m.optInt("pack") == 1
                            save(); opened(); Live.server = null
                            log("노트북에 연결됨 (${fmtClock(got / 2.0 / RATE)}부터 보냄)")
                        }
                        "ack" -> { val got = m.getLong("received") * 2; if (got > sent) odd++; if (got > job.acked) job.acked = got }
                        "update" -> { lines.update(m); Live.lines = lines.last(100); Live.open = lines.open; Live.draft = lines.draft }
                        "state" -> Live.quiet = m.optBoolean("quiet")
                        "mode" -> if (m.optInt("seq") == seq) { want = null; if (m.has("error")) Live.server = "바꾸지 못했어요: " + m.optString("error") }
                        "warning" -> Live.server = m.optString("message")
                        "error" -> if (!open && job.recId != null) return if (stopped || ended() && job.acked == size()) End.DONE else End.GONE
                        "final" -> { m.optJSONArray("lines")?.let { lines.update(JSONObject().put("from", 0).put("lines", it)); Live.lines = lines.last(100) }; return End.DONE }
                    }
                    e = ev.poll()
                }
                val now = SystemClock.elapsedRealtime()
                if (!open) { if (now - born > 20000) return End.RETRY; continue }
                if (stopAt > 0) { if (now - stopAt > 90000) return check(a); continue }
                job.marks.let { if (it != stars) { stars = it; ws.send(JSONObject().put("type", "marks").put("at", JSONArray(it)).toString()) } }      // 늘 전부: 끊긴 사이에 한 표시도 빠지지 않는다
                if (calm() != slow) { slow = !slow; ws.send("{\"type\":\"calm\",\"on\":$slow}") }
                want?.let { if (it.seq != told) { told = it.seq; ws.send(it.text) } }
                while (sent < size() && ws.queueSize() < BACKLOG) {
                    if (packed && !ended() && size() - sent < LEAST) break      // 너무 잘게 보내면 겉봉투가 더 크다
                    val n = read(sent, buf)
                    if (n <= 0) break
                    val b = if (packed) pack(buf, n, sent / 2).toByteString() else buf.toByteString(0, n)
                    if (!ws.send(b)) return End.RETRY
                    sent += n; raw += n; wire += b.size
                }
                if (ended() && sent == size() && job.acked == sent) { save(); ws.send("{\"type\":\"stop\"}"); stopAt = now; stopped = true }
            }
        } finally { ws.cancel() }
    }

    /** 중지를 알린 뒤 답을 못 받았다: 노트북이 마무리했는지 묻는다 */
    private fun check(a: Auth): End = net.call(a, "/api/stream/${job.recId}").use { if (it.isSuccessful && !JSONObject(it.body.string()).optBoolean("alive", true)) End.DONE else End.RETRY }

    companion object {
        private val END = Any()
        const val CHUNK = 16000             // 0.5초
        const val PACK_BAD = 1007           // server/app.py와 같다
        const val LEAST = 6400              // 0.2초
        const val BACKLOG = 256_000L        // 밀린 것을 한꺼번에 쌓지 않는다
        const val LIMIT = 300_000L          // 녹음이 끝난 뒤 연결을 기다리는 시간
    }
}

/** 전체 소리를 파일로 올린다 (웹의 "녹음 파일 올리기"와 같은 길). 사용자가 고른 때만. 다 올리면 true */
fun uploadAll(net: Net, job: Job, read: (Long, ByteArray) -> Int, size: Long, quit: () -> Boolean, save: () -> Unit, progress: (Int) -> Unit): Boolean {
    var end = SystemClock.elapsedRealtime() + 600_000       // 나아가지 못한 채 10분이면 그만둔다
    var fails = 0
    while (!quit() && SystemClock.elapsedRealtime() < end) {
        val a = net.auth()
        if (a == null) { Live.link = if (net.origin == null) Link.OFF else Link.LOGIN; return false }
        try {
            var got = 0L
            var chunk = 1 shl 20
            job.upload?.let { id ->
                net.call(a, "/api/uploads/$id").use { r ->
                    if (r.code == 404) { if (job.closing) return true; job.upload = null; save() }
                    else if (r.isSuccessful) got = JSONObject(r.body.string()).getLong("received") else throw IOException("status")
                }
            }
            if (job.upload == null) {
                net.call(a, "/api/uploads", "POST", net.form("filename" to "${job.name}.wav", "size" to "$size", "num_speakers" to if (job.one) "1" else "0", "stt_langs" to job.langs, "marks" to job.marks.joinToString(","))).use { r ->
                    if (!r.isSuccessful) throw IOException("start")
                    job.upload = JSONObject(r.body.string()).getString("upload_id"); job.closing = false; save()
                }
            }
            chunk = minOf(chunk.toLong(), size).toInt()
            val buf = ByteArray(chunk)
            while (got < size) {
                if (quit()) return false
                val n = read(got, buf)
                if (n <= 0) return false
                net.call(a, "/api/uploads/${job.upload}?offset=$got", "PUT", net.bytes(buf, n)).use { r ->
                    if (r.code == 409) got = JSONObject(r.body.string()).getJSONObject("detail").getLong("received")
                    else if (r.isSuccessful) got = JSONObject(r.body.string()).getLong("received") else throw IOException("chunk")
                }
                fails = 0
                end = SystemClock.elapsedRealtime() + 600_000
                progress((got * 100 / size).toInt())
            }
            job.closing = true
            job.recId = null        // 이제부터는 새로 올린 녹음을 가리킨다
            save()
            net.call(a, "/api/uploads/${job.upload}/finish", "POST", net.form()).use { if (!it.isSuccessful) throw IOException("finish"); job.recId = str(JSONObject(it.body.string()), "id").ifEmpty { null }; return true }
        } catch (_: Net.Expired) { net.expired(a); Live.link = Link.LOGIN; return false }
        catch (_: IOException) { Thread.sleep(retryWait(++fails)) }
    }
    return false
}
