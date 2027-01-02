package app.voicenotes.rectest

import org.json.JSONArray
import org.json.JSONObject
import java.net.URI
import java.net.URLEncoder

/** QR이나 붙여넣은 글에서 노트북 주소를 읽는다. 맞으면 (주소, null), 아니면 (null, 까닭) */
fun readAddress(text: String): Pair<String?, String?> {
    val t = text.trim()
    val where = "노트북 화면의 [설정] → [휴대폰] → [2. 외부 주소]의 QR을 찍어 주세요."
    val u = try { URI(t) } catch (_: Exception) { return null to "주소가 아니에요. $where" }
    val host = u.host?.lowercase() ?: return null to "주소가 아니에요. $where"
    if (host == "github.com" || (u.path ?: "").endsWith(".apk")) return null to "이건 앱을 설치하는 QR이에요. $where"
    if (host == "localhost" || host == "127.0.0.1" || host == "[::1]") return null to "이 주소는 노트북 안에서만 열려요. $where"
    if (!u.scheme.equals("https", true)) return null to "https로 시작하는 주소만 연결할 수 있어요. $where"
    if (u.userInfo != null || (u.path ?: "") !in setOf("", "/") || u.query != null || u.fragment != null) return null to "Voice Notes 주소가 아니에요. $where"
    return "https://$host" + (if (u.port > 0 && u.port != 443) ":${u.port}" else "") to null
}

/** 노트북의 "등록된 휴대폰"에 보일 기종과 버전. 머리글에는 ASCII만 실을 수 있고, 괄호와 ;는 구분하는 글자다 */
fun agentOf(code: Long, model: String, android: String): String {
    val ok = { x: String, n: Int -> x.filter { it in ' '..'~' && it !in "();" }.take(n).trim().ifEmpty { "?" } }
    return "VoiceNotesAndroid/$code (${ok(model, 40)}; Android ${ok(android, 10)})"
}
/** 휴대폰 설정의 기기 이름. 한글이 있을 수 있어 URL 인코딩으로 */
fun nameHeader(name: String?): String = URLEncoder.encode((name ?: "").trim().let { if (it.codePointCount(0, it.length) > 40) it.substring(0, it.offsetByCodePoints(0, 40)) else it }, "UTF-8").replace("+", "%20")

/** 로그인 답의 Set-Cookie에서 로그인 표 */
fun sessionOf(cookies: List<String>): String? = cookies.firstNotNullOfOrNull { Regex("^__Host-vn=([\\w-]{20,})(;|$)").find(it)?.groupValues?.get(1) }

/** 로그인 화면에 적힌 까닭 (틀림, 잠깐 막힘) */
fun loginError(html: String): String? = Regex("<p class=\"e\"[^>]*>([^<]{1,200})</p>").find(html)?.groupValues?.get(1)

/** soft: 아직 다듬는 중인 임시 번역. at: 말이 시작한 때(초), 모르면 -1. wait: 통역이 다 끝나지 않았다, sure: 그 가운데 완성된 통역만 */
data class Line(val who: String, val text: String, val tr: String?, val soft: Boolean = false, val lang: String? = null, val spk: Int = 0, val at: Double = -1.0, val sure: String? = null, val wait: Boolean = false, val star: Boolean = false)

/** 서버가 보내는 글. 웹과 같은 방법으로 바뀐 줄부터 갈아 끼운다 */
class Lines {
    private val rows = ArrayList<JSONObject>()
    private var names = JSONObject()
    var open = ""; private set
    var draft = ""; private set             // 말하는 중인 글의 임시 번역
    val size get() = rows.size

    fun update(m: JSONObject) {
        val from = m.optInt("from")
        if (from > rows.size) return       // 앞이 빠졌다: 다시 붙을 때 처음부터 온다
        while (rows.size > from) rows.removeAt(rows.size - 1)
        m.optJSONArray("lines")?.let { a -> for (i in 0 until a.length()) rows.add(a.getJSONObject(i)) }
        m.optJSONObject("names")?.let { names = it }
        open = ((m.optJSONObject("open")?.optString("text") ?: "") + " " + str(m, "tentative")).trim()
        draft = str(m, "draft").trim()
    }
    fun last(n: Int): List<Line> = rows.takeLast(n).map {
        val k = it.optInt("speaker", 1)
        // tr_parts: [[글, 기다리는 중]...] 확정 전에는 임시 번역이 여기에만 있다
        val parts = it.optJSONArray("tr_parts")
        var soft = false
        val tr = if (parts == null || parts.length() == 0) str(it, "tr") else (0 until parts.length()).map { i -> parts.getJSONArray(i) }
            .filter { p -> !p.isNull(0) && p.optString(0).isNotEmpty() }.joinToString(" ") { p -> if (p.optBoolean(1)) soft = true; p.optString(0) }
        val wait = it.optBoolean("tr_pending")
        Line(str(names, "$k").ifEmpty { "화자 $k" }, str(it, "text"), tr.ifEmpty { null }, soft && tr.isNotEmpty(), str(it, "lang").ifEmpty { null }, k, sure = if (wait) str(it, "tr").ifEmpty { null } else null, wait = wait)
    }
}

/** 차분하게 볼 때: 통역이 완성된 말만. 길게 이어지는 말은 완성된 데까지 보인다 */
fun settled(lines: List<Line>) = lines.mapNotNull { if (!it.wait) it else if (it.sure == null && (it.lang ?: "ko") != "ko") null else it.copy(tr = it.sure, soft = false) }

/** 번역 화면에 보일 말: 짧은 이름과 설명 */
val VIEWS = listOf("통역만" to "외국어로 한 말의 통역만", "한국어 말도" to "한국어로 한 말도 함께", "원문까지" to "외국어 원문까지 모두")
/** 실시간 글의 크기 */
val SIZES = listOf("보통" to 1f, "크게" to 1.4f, "아주 크게" to 1.9f, "가장 크게" to 2.6f)
fun paceName(calm: Boolean) = if (calm) "차분하게" else "빠르게"

/** 다른 기기에서 진행 중인 녹음. mine: 이 휴대폰의 녹음은 뺀다. 연결이 살아 있는 것부터 */
class OnAir(val id: String, val title: String, val tr: Boolean)
fun onAir(t: String, mine: String?): OnAir? {
    val a = JSONArray(t)
    val all = (0 until a.length()).map { a.getJSONObject(it) }.filter { str(it, "id").let { i -> i.isNotEmpty() && i != mine } }
    return (all.firstOrNull { it.optBoolean("connected") } ?: all.firstOrNull())?.let { OnAir(str(it, "id"), str(it, "title"), str(it, "mode") == "translate") }
}

/** 함께 보는 화면의 상태 줄 */
fun watchState(m: JSONObject): String = when {
    m.optBoolean("finishing") -> "녹음이 끝나 마무리하고 있어요"
    !m.optBoolean("connected", true) -> "녹음하는 기기의 연결이 잠깐 끊겼어요. 연결되면 이어져요"
    m.optBoolean("record_only") -> "지금은 소리만 저장하고 있어요. 글은 나오지 않아요"
    m.optBoolean("quiet") -> "소리가 작아요"
    else -> "실시간으로 보는 중"
}

/** 내가 쓰는 언어. 한국어는 늘 들어 있고, 서버와 같은 순서로 적는다 */
val LANG = linkedMapOf("ko" to "한국어", "ja" to "일본어", "en" to "영어", "zh" to "중국어")
fun langsOf(x: Collection<String>) = LANG.keys.filter { it == "ko" || it in x }.joinToString(",")
fun langNames(x: String) = x.split(",").mapNotNull { LANG[it] }.joinToString(" · ")
/** 한 사람이 길게 말해도 끝부분만 (낱말 가운데서 자르지 않는다) */
fun tail(t: String, n: Int): String { if (t.length <= n) return t; val i = t.indexOf(' ', t.length - n); return "… " + if (i < 0) t.takeLast(n) else t.substring(i + 1) }

/** 새 녹음을 시작하는 주소. one: 한 명만 말한다 */
fun startPath(mode: String, langs: String, one: Boolean) = "/ws/stream?num_speakers=${if (one) 1 else 0}" + if (mode == "translate") "&mode=translate&langs=$langs&glossary_on=1&light=0" else "&stt_langs=$langs"

/** 다시 붙기까지 기다리는 시간(ms): 처음엔 자주, 오래 끊기면 배터리를 아낀다 */
fun retryWait(fails: Int): Long = when { fails <= 0 -> 0; fails < 5 -> 1000L * fails; fails < 20 -> 5000; else -> 15000 }
