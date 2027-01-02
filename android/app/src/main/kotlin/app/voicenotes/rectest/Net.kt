package app.voicenotes.rectest

import android.content.Context
import android.os.Build
import android.provider.Settings
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import okhttp3.FormBody
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONObject
import java.io.IOException
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.net.ssl.SSLException

/** 로그인한 노트북. 주소나 로그인 표가 기록에 섞여 나가지 않게 글자로 바꾸지 않는다 */
class Auth(val origin: String, val token: String) { override fun toString() = "Auth" }

/**
 * 노트북 주소와 로그인. 비밀번호는 어디에도 두지 않고, 로그인 표만 Android Keystore의 열쇠로 암호화해 둔다.
 * 표는 받은 주소에만 보낸다: 주소를 함께 묶어(AAD) 암호화해서 다른 주소로는 풀리지도 않는다. 외부 주소는 켤 때마다 바뀌고, 로그인하기 전에
 * 같은 노트북인지 서버가 증명하는 방법이 없으므로 주소가 바뀌면 비밀번호를 다시 묻는다.
 */
class Net(ctx: Context) {
    private val prefs = ctx.applicationContext.getSharedPreferences("net", Context.MODE_PRIVATE)
    val origin get() = prefs.getString("origin", null)
    private val agent = agentOf(ctx.packageManager.getPackageInfo(ctx.packageName, 0).longVersionCode, Build.MODEL, Build.VERSION.RELEASE)
    private val name = nameHeader(try { Settings.Global.getString(ctx.contentResolver, Settings.Global.DEVICE_NAME) } catch (_: Exception) { null })
    @Volatile private var cached: Pair<String, Auth>? = null      // 암호문과 함께 둔다: 다른 화면에서 새로 로그인하면 다시 읽는다

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).setKeySize(256).build())
        }.generateKey()
    }

    fun auth(): Auth? = synchronized(LOCK) {
        val o = origin ?: return null
        val box = prefs.getString("box", null) ?: return null
        cached?.let { if (it.first == box && it.second.origin == o) return it.second }
        try {
            val b = Base64.decode(box, Base64.NO_WRAP)
            val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b, 0, 12)); updateAAD(o.toByteArray()) }
            Auth(o, String(c.doFinal(b, 12, b.size - 12))).also { cached = box to it }
        } catch (_: Exception) { prefs.edit().remove("box").commit(); null }
    }

    private fun save(o: String, token: String) = synchronized(LOCK) {
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()); updateAAD(o.toByteArray()) }
        val out = c.doFinal(token.toByteArray())
        val box = Base64.encodeToString(c.iv + out, Base64.NO_WRAP)
        prefs.edit().putString("origin", o).putString("box", box).commit()
        cached = box to Auth(o, token)
    }

    /** 이 로그인이 풀렸다. 그사이 새로 로그인했으면 그대로 둔다 */
    fun expired(a: Auth) = synchronized(LOCK) { if (auth()?.token == a.token) { prefs.edit().remove("box").commit(); cached = null } }
    fun forget() = synchronized(LOCK) { prefs.edit().clear().commit(); cached = null }

    fun request(o: String, path: String, a: Auth?): Request.Builder {
        require(a == null || a.origin == o)
        return Request.Builder().url(o.toHttpUrl().resolve(path)!!).header("Origin", o).header("User-Agent", agent)
            .apply { if (a != null) header("Cookie", "__Host-vn=${a.token}").header("X-VN-Name", name) }     // 기기 이름은 로그인한 노트북에만
    }

    /** Voice Notes가 맞게 열리는지. 괜찮으면 null. 로그인 표는 보내지 않는다 */
    fun probe(o: String): String? = try {
        http.newCall(request(o, "/health", null).build()).execute().use {
            val ok = it.isSuccessful && try { JSONObject(it.peekBody(2000).string()).optBoolean("ok") } catch (_: Exception) { false }
            if (ok) null else "Voice Notes가 답하지 않아요. 노트북에서 외부 주소가 켜져 있는지 봐 주세요. (${it.code})"
        }
    } catch (e: IOException) { why(e) }

    /** 맞으면 null, 아니면 까닭 */
    fun login(o: String, password: String): String? = try {
        http.newCall(request(o, "/login", null).post(FormBody.Builder().add("password", password).build()).build()).execute().use {
            val t = if (it.code == 303) sessionOf(it.headers("Set-Cookie")) else null
            if (t != null) { save(o, t); null } else loginError(it.peekBody(20000).string()) ?: "로그인하지 못했어요. 노트북에서 비밀번호를 정했는지 봐 주세요. (${it.code})"
        }
    } catch (e: IOException) { why(e) }

    private fun why(e: IOException) = if (e is SSLException) "안전한 연결을 확인하지 못해 멈췄어요. 주소가 맞는지 봐 주세요." else "연결하지 못했어요. 인터넷과 노트북의 외부 주소를 확인해 주세요."

    class Expired : IOException()

    /** 로그인한 노트북에 묻는다. 로그인이 풀렸으면 Expired */
    fun call(a: Auth, path: String, method: String = "GET", body: RequestBody? = null, range: String? = null): Response {
        val r = http.newCall(request(a.origin, path, a).method(method, body).apply { if (range != null) header("Range", range) }.build()).execute()
        if (r.code == 401) { r.close(); throw Expired() }
        return r
    }
    fun form(vararg f: Pair<String, String>): RequestBody = FormBody.Builder().apply { f.forEach { (k, v) -> add(k, v) } }.build()
    fun json(s: String): RequestBody = s.toRequestBody("application/json".toMediaType())
    fun bytes(b: ByteArray, n: Int): RequestBody = b.toRequestBody("application/octet-stream".toMediaType(), 0, n)

    companion object {
        private const val ALIAS = "vn-session"
        private val LOCK = Any()
        /** 다른 곳으로 넘기는 답은 따라가지 않는다 (로그인 표가 딴 곳에 가지 않게) */
        val http: OkHttpClient by lazy {
            OkHttpClient.Builder().followRedirects(false).followSslRedirects(false).connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
                .writeTimeout(60, TimeUnit.SECONDS).pingInterval(10, TimeUnit.SECONDS).build()
        }
    }
}
