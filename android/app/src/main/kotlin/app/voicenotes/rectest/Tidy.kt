package app.voicenotes.rectest

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs

/** 노트북에 있는지 확인하면 휴대폰에서 지울 소리. up: 파일로 올린 것 */
data class Clear(val id: String, val uri: String, val bytes: Long, val up: Boolean)

fun clearsOf(s: String): List<Clear> = JSONArray(s).let { a -> (0 until a.length()).map { i -> a.getJSONObject(i).let { Clear(it.getString("id"), it.getString("uri"), it.getLong("bytes"), it.getBoolean("up")) } } }
fun clearsText(l: List<Clear>) = JSONArray(l.map { JSONObject().put("id", it.id).put("uri", it.uri).put("bytes", it.bytes).put("up", it.up) }).toString()

/** 노트북의 녹음이 휴대폰의 소리를 다 담고 있나. 올린 파일은 서버가 크기를 맞춰 보고 원본째 두므로 있기만 하면 된다 */
fun holds(o: JSONObject, c: Clear): Boolean = str(o, "id") == c.id && (c.up || str(o, "status") !in setOf("recording", "finishing", "error", "") && abs(o.optDouble("duration", -1.0) - c.bytes / 2.0 / RATE) < 0.5)

private val BUSY_TIDY = Any()

/** 노트북에 다 저장된 것을 하나씩 확인하고 휴대폰의 소리를 지운다. 확인하지 못하면 그대로 두고 다음에 다시 본다. 화면 스레드에서 부르지 않는다 */
fun tidy(store: Store, net: Net) = synchronized(BUSY_TIDY) {
    for (c in store.clears()) {
        val o = try { JSONObject(net.ask("/api/recordings/${c.id}")) } catch (_: Told) { return@synchronized } catch (_: org.json.JSONException) { return@synchronized }
        if (holds(o, c) && store.erase(c.uri)) store.unclear(c)
    }
}
