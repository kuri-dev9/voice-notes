package app.voicenotes.rectest

import org.json.JSONObject
import java.net.URI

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

/** 로그인 답의 Set-Cookie에서 로그인 표 */
fun sessionOf(cookies: List<String>): String? = cookies.firstNotNullOfOrNull { Regex("^__Host-vn=([\\w-]{20,})(;|$)").find(it)?.groupValues?.get(1) }

/** 로그인 화면에 적힌 까닭 (틀림, 잠깐 막힘) */
fun loginError(html: String): String? = Regex("<p class=\"e\"[^>]*>([^<]{1,200})</p>").find(html)?.groupValues?.get(1)

data class Line(val who: String, val text: String, val tr: String?)

/** 서버가 보내는 글. 웹과 같은 방법으로 바뀐 줄부터 갈아 끼운다 */
class Lines {
    private val rows = ArrayList<JSONObject>()
    private var names = JSONObject()
    var open = ""; private set
    val size get() = rows.size

    fun update(m: JSONObject) {
        val from = m.optInt("from")
        if (from > rows.size) return       // 앞이 빠졌다: 다시 붙을 때 처음부터 온다
        while (rows.size > from) rows.removeAt(rows.size - 1)
        m.optJSONArray("lines")?.let { a -> for (i in 0 until a.length()) rows.add(a.getJSONObject(i)) }
        m.optJSONObject("names")?.let { names = it }
        open = ((m.optJSONObject("open")?.optString("text") ?: "") + " " + str(m, "tentative")).trim()
    }
    fun last(n: Int): List<Line> = rows.takeLast(n).map {
        val k = it.optInt("speaker", 1)
        Line(str(names, "$k").ifEmpty { "화자 $k" }, str(it, "text"), str(it, "tr").ifEmpty { null })
    }
    private fun str(o: JSONObject, k: String) = if (o.isNull(k)) "" else o.optString(k)
}

val NOTE_LANGS = listOf("ko" to "한국어", "ko,ja" to "한국어 · 일본어", "ko,ja,en" to "한국어 · 일본어 · 영어")
val TR_LANGS = listOf("ko,en" to "영어 → 한국어", "ko,ja" to "일본어 → 한국어", "ko,ja,en" to "일본어 · 영어 → 한국어")
/** 한 사람이 길게 말해도 끝부분만 (낱말 가운데서 자르지 않는다) */
fun tail(t: String, n: Int): String { if (t.length <= n) return t; val i = t.indexOf(' ', t.length - n); return "… " + if (i < 0) t.takeLast(n) else t.substring(i + 1) }

/** 번역에 쓴 언어를 파일 올리기의 회의 언어로 */
fun plainLangs(mode: String, langs: String) = if (mode != "translate") langs else if ("en" in langs) "ko,ja,en" else "ko,ja"

/** 다시 붙기까지 기다리는 시간(ms): 처음엔 자주, 오래 끊기면 배터리를 아낀다 */
fun retryWait(fails: Int): Long = when { fails <= 0 -> 0; fails < 5 -> 1000L * fails; fails < 20 -> 5000; else -> 15000 }
