package app.voicenotes.rectest

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.os.SystemClock
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.security.MessageDigest

/** 앱의 새 시험판. code는 versionCode이고 릴리스 이름(android-test-6)의 숫자와 같다 */
data class Release(val code: Int, val url: String, val sha: String, val size: Long)

/** 저장소의 릴리스 가운데 have보다 새로운 것 중 가장 새것. prefix로 시작하는 주소와 SHA-256이 있는 것만 믿는다 */
fun newest(json: String, have: Int, prefix: String): Release? = JSONArray(json).let { a ->
    (0 until a.length()).map(a::getJSONObject).mapNotNull { o ->
        val code = Regex("^android-test-(\\d{1,6})$").find(str(o, "tag_name"))?.groupValues?.get(1)?.toInt() ?: return@mapNotNull null
        if (code <= have || o.optBoolean("draft")) return@mapNotNull null
        val files = o.optJSONArray("assets") ?: JSONArray()
        val f: JSONObject = (0 until files.length()).map(files::getJSONObject).firstOrNull { str(it, "name") == "voice-notes-test.apk" } ?: return@mapNotNull null
        val sha = str(f, "digest").removePrefix("sha256:")
        val url = str(f, "browser_download_url")
        val size = f.optLong("size")
        if (!Regex("[0-9a-f]{64}").matches(sha) || !url.startsWith(prefix) || size !in 1..100_000_000L) null else Release(code, url, sha, size)
    }.maxByOrNull { it.code }
}

/** 업데이트의 지금 상태. 화면이 새로 만들어져도 이어진다 */
object Up {
    @Volatile var release: Release? = null
    @Volatile var top = false               // 설정에서 새 버전을 찾았다: 홈 맨 위의 알림 카드를 보여 준다
    @Volatile var checked = 0L              // 마지막으로 확인한 때 (elapsedRealtime)
    @Volatile var percent = -1              // 내려받는 중이면 0~100, 설치를 맡겼으면 101
    @Volatile var at = 0L                   // percent가 마지막으로 바뀐 때
    @Volatile var note: String? = null      // 안 된 까닭
    @Volatile var id = -1                   // 지금 하는 설치. 버린 설치의 늦은 답은 듣지 않는다
    @Volatile var ask: Intent? = null       // Android가 설치를 묻는 화면. 앱 화면이 보일 때 연다
    fun step(p: Int) { percent = p; at = SystemClock.elapsedRealtime() }
    private val fresh get() = SystemClock.elapsedRealtime() - at < 60_000       // 답이 없으면 1분만 기다린다
    val busy get() = percent >= 0 && fresh
    /** 설치를 맡겼다: 곧 앱이 꺼질 수 있으니 녹음을 시작하지 않는다. 내려받는 동안에는 녹음해도 된다 (내려받기가 멈춘다) */
    val installing get() = percent > 100 && fresh
}

private val GATE = Any()

/** 녹음이나 보내기를 시작할 때: 내려받거나 기다리던 설치를 모두 버린다. 나중에 설치를 눌러 앱이 꺼지지 않게. Live.state를 바꾼 뒤에 부른다 */
fun dropUpdate(c: Context) = synchronized(GATE) {
    Up.id = -1
    Up.ask = null
    Up.step(-1)
    try { c.packageManager.packageInstaller.let { pi -> pi.mySessions.forEach { pi.abandonSession(it.sessionId) } } } catch (e: Exception) { android.util.Log.w(TAG, "하던 업데이트를 버리지 못함", e) }
}

/** 다른 곳으로 넘기는 답을 따라가는 것은 여기뿐이다 (GitHub의 파일 창고). 노트북의 로그인 표는 싣지 않는다 */
private val web by lazy { Net.http.newBuilder().followRedirects(true).build() }
private fun get(url: String) = web.newCall(Request.Builder().url(url).header("User-Agent", "VoiceNotesAndroid").build()).execute()

private fun have(c: Context) = c.packageManager.getPackageInfo(c.packageName, 0).longVersionCode.toInt()

/** 새 버전을 확인한다. 화면 스레드에서 부르지 않는다 */
fun findUpdate(c: Context): Release? {
    val t = try { get(c.getString(R.string.releases)).use { if (it.isSuccessful) it.body.string() else throw IOException("${it.code}") } }
        catch (_: IOException) { throw Told("새 버전을 확인하지 못했어요. 인터넷을 확인하고 잠시 뒤 다시 해 주세요.") }
    val r = try { newest(t, have(c), c.getString(R.string.downloads)) } catch (_: org.json.JSONException) { throw Told("새 버전을 확인하지 못했어요. 잠시 뒤 다시 해 주세요.") }
    Up.release = r
    Up.checked = SystemClock.elapsedRealtime()
    return r
}

/** 내려받으면서 바로 시스템의 설치 자리에 쓴다 (휴대폰에 파일을 남기지 않는다). 해시가 맞을 때만 설치를 맡기고, 서명이 같은지는 Android가 본다 */
fun update(c: Context, r: Release) {
    val pi = c.packageManager.packageInstaller
    pi.mySessions.forEach { try { pi.abandonSession(it.sessionId) } catch (_: Exception) { } }      // 하다 만 것
    val id = pi.createSession(PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
        setAppPackageName(c.packageName)
        setSize(r.size)
        if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
    })
    Up.id = id
    try {
        pi.openSession(id).use { s ->
            val md = MessageDigest.getInstance("SHA-256")
            get(r.url).use { res ->
                if (!res.isSuccessful) throw IOException("${res.code}")
                val input = res.body.byteStream()
                s.openWrite("app.apk", 0, r.size).use { out ->
                    val b = ByteArray(65536)
                    var got = 0L
                    while (true) {
                        if (Live.state != State.IDLE) throw Told("녹음이나 보내기를 시작해서 업데이트를 멈췄어요. 끝난 뒤 다시 눌러 주세요.")
                        val n = input.read(b)
                        if (n < 0) break
                        got += n
                        if (got > r.size) break
                        out.write(b, 0, n)
                        md.update(b, 0, n)
                        Up.step((got * 100 / r.size).toInt())
                    }
                    s.fsync(out)
                    if (got != r.size) throw IOException("size")
                }
            }
            if (md.digest().joinToString("") { "%02x".format(it) } != r.sha) throw Told("내려받은 파일이 올린 것과 달라서 설치하지 않았어요. 잠시 뒤 다시 해 주세요.")
            val flag = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0     // 시스템이 결과를 적어 넣는다
            synchronized(GATE) {
                if (Live.state != State.IDLE || Up.id != id) throw Told("녹음이나 보내기를 시작해서 업데이트를 멈췄어요. 끝난 뒤 다시 눌러 주세요.")
                Up.step(101)
                s.commit(PendingIntent.getBroadcast(c, 0, Intent(c, UpdateReceiver::class.java), flag).intentSender)
            }
        }
    } catch (e: Exception) {
        try { pi.abandonSession(id) } catch (_: Exception) { }
        Up.step(-1)
        if (Live.state != State.IDLE) throw Told("녹음이나 보내기를 시작해서 업데이트를 멈췄어요. 끝난 뒤 다시 눌러 주세요.")
        throw if (e is IOException) Told("새 버전을 내려받지 못했어요. 인터넷을 확인하고 다시 눌러 주세요.") else e
    }
}

/** 설치 결과. 성공하면 앱이 새것으로 바뀌면서 꺼지므로 여기에는 거의 오지 않는다 */
class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        if (i.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -2) != Up.id) return
        val st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        Up.step(-1)
        if (st == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            @Suppress("DEPRECATION")
            Up.ask = i.getParcelableExtra(Intent.EXTRA_INTENT)
            return
        }
        Up.note = when (st) {
            PackageInstaller.STATUS_SUCCESS -> null
            PackageInstaller.STATUS_FAILURE_ABORTED -> "업데이트를 취소했어요."
            PackageInstaller.STATUS_FAILURE_STORAGE -> "휴대폰의 저장 공간이 모자라 설치하지 못했어요."
            PackageInstaller.STATUS_FAILURE_BLOCKED -> "휴대폰의 보안 설정이 설치를 막았어요."
            PackageInstaller.STATUS_FAILURE_CONFLICT, PackageInstaller.STATUS_FAILURE_INCOMPATIBLE -> "설치하지 못했어요. 새 파일의 서명이 지금 앱과 달라요."
            else -> "설치하지 못했어요 (번호 $st). 다시 눌러 주세요."
        }
    }
}
