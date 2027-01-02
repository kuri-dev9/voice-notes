package app.voicenotes.rectest

import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale

// 노트북에 있는 지난 녹음을 읽는 계산. Android 없이 시험할 수 있는 것만 둔다

internal fun str(o: JSONObject, k: String) = if (o.isNull(k)) "" else o.optString(k)

fun langName(x: String?) = LANG[x] ?: ""

/** 언어나 화자 하나만 골라 보기. 둘 다 비면 모두 */
data class Pick(val lang: String? = null, val spk: Int? = null) {
    fun has(l: Line) = (lang == null || l.lang == lang) && (spk == null || l.spk == spk)
}

/** 고를 수 있는 것: 지금 글에 나온 언어와 화자만 */
fun picks(lines: List<Line>): List<Pair<String, Pick>> = buildList {
    add("모두 보기" to Pick())
    for ((k, n) in LANG) if (lines.any { it.lang == k }) add("${n}로 한 말만" to Pick(lang = k))
    lines.filter { it.spk > 0 }.distinctBy { it.spk }.sortedBy { it.spk }.forEach { add("${it.who}만" to Pick(spk = it.spk)) }
}

/** 통역 화면에 보일 말인가. 한국어로 한 말은 통역이 없으므로 원문을 켰거나 한국어를 골랐을 때만 */
fun heard(l: Line, pick: Pick, orig: Boolean) = pick.has(l) && (orig || l.tr != null || (l.lang ?: "ko") != "ko" || pick.lang == "ko")

val BUSY = setOf("recording", "finishing", "transcribing", "summarizing", "queued", "converting")

/** 노트북의 녹음 하나 */
data class Item(val id: String, val title: String, val at: Instant?, val sec: Double, val status: String, val translate: Boolean, val deleted: Boolean, val sound: Boolean = true, val brief: String = "") {
    val busy get() = status in BUSY
    fun name(zone: ZoneId = ZoneId.systemDefault()) = title.ifEmpty { dayName(at, zone) }
    fun note(zone: ZoneId = ZoneId.systemDefault()) = listOfNotNull(if (title.isEmpty()) null else dayName(at, zone), if (sec > 0) fmtClock(sec) else null, if (translate) "번역" else null, statusText(status)).joinToString(" · ")
}

fun statusText(s: String): String? = when (s) {
    "recording" -> "녹음하는 중"; "finishing" -> "마무리하는 중"; "converting" -> "소리를 준비하는 중"; "queued" -> "차례를 기다리는 중"
    "transcribing" -> "글을 만드는 중"; "summarizing" -> "요약을 만드는 중"; "recorded" -> "아직 글이 없어요"; "error" -> "문제가 생겼어요"; else -> null
}

/** 서버의 시각. 예전 기록에는 시간대가 없고 UTC다 */
fun whenOf(s: String): Instant? = try { OffsetDateTime.parse(s).toInstant() } catch (_: Exception) { try { LocalDateTime.parse(s).toInstant(ZoneOffset.UTC) } catch (_: Exception) { null } }

fun dayName(at: Instant?, zone: ZoneId, now: Instant = Instant.now()): String {
    val t = (at ?: return "날짜를 모르는 녹음").atZone(zone)
    return t.format(DateTimeFormatter.ofPattern(if (t.year == now.atZone(zone).year) "M월 d일 a h:mm" else "yyyy년 M월 d일 a h:mm", Locale.KOREAN))
}

fun itemOf(o: JSONObject) = Item(o.getString("id"), str(o, "title").trim(), whenOf(str(o, "created_at")), o.optDouble("duration", 0.0).let { if (it.isNaN()) 0.0 else it },
    str(o, "status"), str(o, "mode") == "translate", str(o, "deleted_at").isNotEmpty(), !audioGone(o), str(o, "brief").trim())

/** 새것부터 */
fun itemsOf(json: String): List<Item> = JSONArray(json).let { a -> (0 until a.length()).map { itemOf(a.getJSONObject(it)) } }.sortedByDescending { it.at ?: Instant.EPOCH }

internal fun numbers(a: JSONArray?): List<Double> = if (a == null) listOf() else (0 until a.length()).map { a.optDouble(it) }.filter { !it.isNaN() }

/** 중요 표시한 줄: 그때 하던 말, 쉬는 중이었으면 바로 앞의 말 (노트북의 server/find.py와 같다). 시각을 모르는 글에는 없다 */
fun starOf(lines: List<Line>, at: Double): Int = if (lines.none { it.at >= 0 }) -1 else lines.indexOfLast { it.at in 0.0..at }.coerceAtLeast(0)

/** 찾은 녹음. where: title note summary line */
class Hit(val id: String, val where: String, val at: Double, val text: String) {
    fun line() = when (where) { "title" -> ""; "note" -> "적어 둔 내용: $text"; "summary" -> "요약: $text"; else -> (if (at >= 0) fmtClock(at) + " " else "") + text }
}
fun hitsOf(json: String): List<Hit> = JSONArray(json).let { a -> (0 until a.length()).map { a.getJSONObject(it) }.map { Hit(it.getString("id"), str(it, "where"), it.optDouble("at", -1.0).let { x -> if (x.isNaN()) -1.0 else x }, str(it, "text")) } }

/** 녹음 하나의 글과 요약 */
class Note(o: JSONObject) {
    val item = itemOf(o)
    val marks = numbers(o.optJSONArray("marks"))
    val lines: List<Line> = plainLines(o).let { all -> val on = marks.map { starOf(all, it) }.toSet(); if (on.isEmpty()) all else all.mapIndexed { i, l -> if (i in on) l.copy(star = true) else l } }
    private fun plainLines(o: JSONObject): List<Line> = run {
        val names = o.optJSONObject("speaker_names") ?: JSONObject()
        val a = o.optJSONArray("lines")
        if (a != null && a.length() > 0) (0 until a.length()).map { i ->
            val l = a.getJSONObject(i)
            val k = l.optInt("speaker", 1)
            Line(str(names, "$k").ifEmpty { "화자 $k" }, str(l, "text"), str(l, "tr").ifEmpty { null }, lang = str(l, "lang").ifEmpty { null }, spk = k, at = l.optDouble("start", -1.0))
        } else str(o, "transcript").lines().filter { it.isNotBlank() }.map { Line("", it.trim(), null) }
    }
    val hasTr = item.translate || lines.any { it.tr != null }       // 회의 녹음에도 통역이 있을 수 있다
    val brief = plain(o, "brief")
    val detail = plain(o, "detail")
    val stale = o.optBoolean("summary_stale")
    val edited = o.optJSONObject("summaries")?.let { s -> listOf("brief", "detail").any { s.optJSONObject(it)?.optBoolean("edited") == true } } ?: false
    val stopping = o.optBoolean("stopping")
    val error = str(o, "error")
    val sumError = if (o.optJSONObject("summary_fail")?.optBoolean("stopped") == true) "" else str(o, "summary_error")
    /** 이 줄의 중요 표시를 켜거나 끈 뒤의 표시 전부 */
    fun toggled(l: Line): List<Double> {
        val k = lines.indexOf(l)
        return if (l.star) marks.filter { starOf(lines, it) != k } else (marks + l.at).sorted()
    }
    /** 공유할 수 있는 것: (이름, 글) */
    fun shares(): List<Pair<String, String>> {
        val head = item.name() + "\n" + item.note() + "\n\n"
        fun talk(f: (Line) -> String): String {
            val many = lines.distinctBy { it.spk }.size > 1
            return lines.joinToString("\n") { (if (it.star) "★ " else "") + (if (many && it.who.isNotEmpty()) "[${it.who}] " else "") + f(it) }
        }
        return buildList {
            if (brief.isNotEmpty()) add("간략 요약" to head + brief)
            if (detail.isNotEmpty()) add("상세 요약" to head + detail)
            if (lines.isNotEmpty()) {
                if (hasTr) add("통역" to head + talk { it.tr ?: it.text })
                add((if (hasTr) "원문" else "대화 글") to head + talk { it.text })
            }
        }
    }
    val hasSummary get() = brief.isNotEmpty() || detail.isNotEmpty()
    private fun plain(o: JSONObject, k: String) = o.optJSONObject("summaries")?.optJSONObject(k)?.let { str(it, "plain") }?.trim() ?: ""
}

/** 요약에 쓸 AI의 순위: (서버에 확인시킬 순위, 사용자에게 보일 말). 정한 것이 없으면 null */
fun engines(json: String): Pair<String, String>? {
    val a = JSONObject(json).optJSONArray("order") ?: return null
    val all = (0 until a.length()).map { a.getJSONObject(it) }
    if (all.isEmpty()) return null
    val out = all.filter { it.optString("backend") != "ollama" || it.optBoolean("remote") }.map { o -> str(o, "company").ifEmpty { str(o, "name") } }.distinct()
    val names = all.map { str(it, "name") }
    return all.joinToString(",") { it.getString("backend") } to "${names[0]}로 만들어요." + (if (names.size > 1) " 안 되면 ${names.drop(1).joinToString(", ")} 순서로 이어서 해요." else "") + "\n\n" +
        if (out.isEmpty()) "노트북 안에서만 만들고, 글이 밖으로 나가지 않아요." else "회의 글이 ${out.joinToString(", ")}에 보내질 수 있어요."
}

fun fmtSize(b: Long) = if (b < 1_000_000) "1MB 미만" else "${(b + 500_000) / 1_000_000}MB"

/** 서버가 적어 준 까닭 */
fun detailOf(body: String): String? = try {
    val o = JSONObject(body)
    (o.optJSONObject("detail")?.let { str(it, "message") } ?: str(o, "detail")).ifEmpty { null }
} catch (_: Exception) { null }
