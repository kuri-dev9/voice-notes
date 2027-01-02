package app.voicenotes.rectest

import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.ParcelFileDescriptor
import android.os.StatFs
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

const val TAG = "VoiceNotesTest"

/**
 * 소리는 보내는 동안만 Music/VoiceNotes에 두고 (연결이 끊기거나 앱이 꺼져도 잃지 않게), 노트북에 다 저장된 것을 확인하면 지운다 (Tidy.kt).
 * 받아쓴 글은 휴대폰에 저장하지 않는다. 잰 값(소리가 빠진 곳 등)만 앱 안의 작은 파일 하나에 덮어쓴다.
 */
class Store(private val ctx: Context) {
    private val prefs = ctx.getSharedPreferences("rec", Context.MODE_PRIVATE)
    private val events = File(ctx.filesDir, "events.txt")       // 녹음하는 동안 한 줄씩 바로 적는다
    private val report = File(ctx.filesDir, "last.txt")

    val lastUri get() = prefs.getString("lastUri", null)?.let(Uri::parse)
    val lastSummary get() = prefs.getString("lastSummary", null)
    val lastWhy get() = prefs.getString("lastWhy", "")!!
    val lastReport get() = if (report.exists()) report.readText() else ""

    /** 노트북으로 보낼 녹음. 앱이 꺼져도 어디까지 보냈는지 남는다 */
    var job: Job?
        get() = prefs.getString("job", null)?.let { try { Job.of(it) } catch (_: Exception) { null } }
        set(j) { prefs.edit().apply { if (j == null) remove("job") else { putString("job", j.json()); j.recId?.let { putString("wav_$it", j.uri) } } }.commit() }
    /** 노트북의 녹음에 맞는 이 휴대폰의 소리 파일. 이 앱을 깐 뒤 녹음한 것만 안다 */
    fun wav(recId: String): Uri? = prefs.getString("wav_$recId", null)?.let(Uri::parse)
    /** 다 보낸 뒤에도 소리를 휴대폰에 남긴다 */
    var keep: Boolean get() = prefs.getBoolean("keep", false); set(x) = prefs.edit().putBoolean("keep", x).apply()

    /** 다 보낸 소리: 노트북에 온전히 있는지 확인할 차례에 넣는다. 확인하기 전에는 노트북에 있다고 보지 않는다 */
    fun check(j: Job) = synchronized(LOCK) {
        val id = j.recId
        if (id != null) prefs.edit().putString("clear", clearsText(clears().filter { it.uri != j.uri } + Clear(id, j.uri, j.size, j.upload != null))).commit()
    }
    /** 노트북에 온전히 있는 것을 확인했다 */
    fun safe(uri: String) = synchronized(LOCK) { prefs.edit().putStringSet("sent", sent() + uri).commit() }
    private fun sent(): Set<String> = prefs.getStringSet("sent", null) ?: setOf()
    fun clears(): List<Clear> = clearsOf(prefs.getString("clear", null) ?: "[]")
    fun unclear(c: Clear) = synchronized(LOCK) { prefs.edit().putString("clear", clearsText(clears().filter { it.uri != c.uri })).commit() }
    /** [나중에 보내기]를 누른 녹음: 저절로 다시 보내지 않는다 */
    var later: String? get() = prefs.getString("later", null); set(x) = prefs.edit().putString("later", x).apply()

    /** 이 앱이 만든 소리 하나를 지우고 가리키던 것도 지운다. 이미 없으면 지운 것으로 본다 */
    fun erase(uri: String): Boolean = synchronized(LOCK) {
        try { ctx.contentResolver.delete(Uri.parse(uri), null, null) } catch (e: Exception) { android.util.Log.w(TAG, "지우지 못함", e); return false }
        prefs.edit().apply {
            prefs.all.forEach { (k, v) -> if (k.startsWith("wav_") && v == uri) remove(k) }
            if (prefs.getString("lastUri", null) == uri) remove("lastUri")
            putStringSet("sent", sent() - uri)
        }.commit()
        true
    }

    /** 휴대폰에 남은 이 앱의 소리: (주소, 바이트, 노트북에 있나). 다른 앱의 소리는 보이지도 않는다 */
    fun left(): List<Triple<String, Long, Boolean>> = try {
        val at = MediaStore.Audio.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val have = sent()
        ctx.contentResolver.query(at, arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.SIZE), "${MediaStore.MediaColumns.RELATIVE_PATH} = ? AND ${MediaStore.MediaColumns.OWNER_PACKAGE_NAME} = ?",
            arrayOf(Environment.DIRECTORY_MUSIC + "/VoiceNotes/", ctx.packageName), null)?.use { c ->
            buildList { while (c.moveToNext()) { val u = android.content.ContentUris.withAppendedId(at, c.getLong(0)).toString(); add(Triple(u, c.getLong(1), u in have)) } }
        } ?: listOf()
    } catch (e: Exception) { android.util.Log.w(TAG, "남은 소리를 세지 못함", e); listOf() }

    var view: Int get() = prefs.getInt("view", if (prefs.getBoolean("orig", false)) 2 else 0).coerceIn(0, 2); set(x) = prefs.edit().putInt("view", x).apply()     // 번역 화면에 보일 말 (VIEWS). orig: 시험판 10까지의 [원문도 보기]
    var size: Int get() = prefs.getInt("size", 0).coerceIn(0, 3); set(x) = prefs.edit().putInt("size", x).apply()      // 실시간 글의 크기 (SIZES)
    var calm: Boolean get() = prefs.getBoolean("calm", true); set(x) = prefs.edit().putBoolean("calm", x).apply()      // 글을 차분하게: 완성된 것만 모아서
    var mode: String get() = prefs.getString("mode", "notes")!!; set(x) = prefs.edit().putString("mode", x).apply()
    var held: Boolean get() = prefs.getBoolean("held", false); set(x) = prefs.edit().putBoolean("held", x).apply()      // 목록을 꾹 눌러 봤다: 안내를 그만 보인다
    var one: Boolean get() = prefs.getBoolean("one", false); set(x) = prefs.edit().putBoolean("one", x).apply()
    /** 내가 쓰는 언어: 녹음과 번역이 같이 쓴다. 시험판 7까지 따로 고른 것이 있으면 합친다 */
    var langs: String
        get() = prefs.getString("langs", null) ?: langsOf(listOf("langs_notes", "langs_translate").mapNotNull { prefs.getString(it, null) }.flatMap { it.split(",") }.ifEmpty { listOf("ja") })
        set(x) = prefs.edit().putString("langs", x).apply()

    /** 끝난 녹음을 읽는다. 소리만(머리 44바이트를 빼고) */
    fun open(uri: String): Pair<ParcelFileDescriptor, Long>? = try {
        ctx.contentResolver.openFileDescriptor(Uri.parse(uri), "r")?.let { it to (it.statSize - WAV_HEAD).coerceAtLeast(0) / 2 * 2 }
    } catch (_: Exception) { null }

    fun free() = StatFs((ctx.getExternalFilesDir(null) ?: ctx.filesDir).path).availableBytes

    fun create(): Pair<Uri, String> {
        val name = "rectest_" + SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        val uri = ctx.contentResolver.insert(MediaStore.Audio.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, "$name.wav")
            put(MediaStore.MediaColumns.MIME_TYPE, MimeTypeMap.getSingleton().getMimeTypeFromExtension("wav") ?: "audio/x-wav")
            put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_MUSIC + "/VoiceNotes")
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }) ?: error("저장할 파일을 만들지 못했어요")
        events.writeText("")
        prefs.edit().putString("uri", uri.toString()).putString("name", name).commit()
        return uri to name
    }

    fun event(line: String) = try { events.appendText(line + "\n") } catch (_: Exception) { }
    fun eventsText() = if (events.exists()) events.readText() else ""

    fun publish(uri: Uri) {
        ctx.contentResolver.update(uri, ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }, null, null)
    }

    /** 결과를 남기고 '녹음 중' 표시를 지운다 */
    fun done(uri: Uri, name: String, summary: String, why: String, text: String) {
        report.writeText(text)
        prefs.edit().putString("lastUri", uri.toString()).putString("lastSummary", summary).putString("lastWhy", why).remove("uri").remove("name").commit()
    }

    /** 노트북으로 보낸 결과를 기록에 덧붙인다 */
    fun append(more: String) {
        try {
            report.appendText(more)
        } catch (e: Exception) { android.util.Log.w(TAG, "기록을 덧붙이지 못함", e) }
    }

    /** 만들다 만 빈 파일을 지운다 (이 앱이 방금 만든 것만) */
    fun discard(uri: Uri) {
        try { ctx.contentResolver.delete(uri, null, null) } catch (_: Exception) { }
        prefs.edit().remove("uri").remove("name").commit()
    }

    /** 지난 녹음이 갑자기 끊겼으면 그때까지의 소리를 살린다. 살린 것이 있으면 알려 줄 말을 돌려준다 */
    fun recover(fromRec: Boolean = false): String? = synchronized(LOCK) {
        if (!fromRec && Live.state != State.IDLE) return null
        val uri = prefs.getString("uri", null)?.let(Uri::parse) ?: return null
        val name = prefs.getString("name", "rectest")!!
        try {
            val sec = ctx.contentResolver.openFileDescriptor(uri, "rw")!!.use { fd ->
                val data = (fd.statSize - WAV_HEAD).coerceAtLeast(0) / 2 * 2
                if (data > 0) FileOutputStream(fd.fileDescriptor).channel.write(ByteBuffer.wrap(wavHead(data)), 0)
                data / 2.0 / RATE
            }
            job?.takeIf { it.uri == uri.toString() }?.let { j ->
                if (sec <= 0) job = null else { j.size = (sec * RATE).toLong() * 2; if (j.state == "ACTIVE" && j.recId == null) j.state = "UNSENT"; job = j }
            }
            if (sec <= 0) { discard(uri); return "지난 녹음이 시작하자마자 끊겨 남은 소리가 없어요." }
            publish(uri)
            val why = "녹음 도중 앱이 꺼졌어요. ${exitReason()}"
            val sum = "끊긴 녹음: ${fmtMin(sec)}까지 저장됨"
            done(uri, name, sum, why, "$sum\n$why\n\n[있었던 일]\n${eventsText()}")
            return "지난 녹음이 갑자기 끊겼어요. 그때까지의 ${fmtMin(sec)}는 살렸어요."
        } catch (e: Exception) {
            prefs.edit().remove("uri").remove("name").commit()
            return "지난 녹음이 갑자기 끊겼는데 파일을 열지 못했어요 (${e.javaClass.simpleName})."
        }
    }

    private companion object { val LOCK = Any() }

    private fun exitReason(): String {
        if (Build.VERSION.SDK_INT < 30) return ""
        val x = ctx.getSystemService(ActivityManager::class.java).getHistoricalProcessExitReasons(ctx.packageName, 0, 1).firstOrNull() ?: return ""
        val w = when (x.reason) {
            ApplicationExitInfo.REASON_LOW_MEMORY -> "메모리가 모자라 시스템이 껐어요"
            ApplicationExitInfo.REASON_CRASH, ApplicationExitInfo.REASON_CRASH_NATIVE -> "앱에 오류가 났어요"
            ApplicationExitInfo.REASON_ANR -> "앱이 응답하지 않아 꺼졌어요"
            ApplicationExitInfo.REASON_USER_REQUESTED, ApplicationExitInfo.REASON_USER_STOPPED -> "사용자나 설정에서 앱을 멈췄어요"
            ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE -> "배터리나 자원을 많이 써서 시스템이 껐어요"
            ApplicationExitInfo.REASON_SIGNALED -> "시스템이 강제로 껐어요"
            else -> "까닭은 알 수 없어요"
        }
        return "$w (번호 ${x.reason}, ${SimpleDateFormat("HH:mm:ss", Locale.US).format(Date(x.timestamp))})."
    }
}

/** WAV를 이어서 쓴다. 5초마다 길이를 고치고 디스크에 내려, 갑자기 꺼져도 그때까지는 들을 수 있다 */
class WavOut(private val fd: ParcelFileDescriptor) {
    private val ch = FileOutputStream(fd.fileDescriptor).channel
    private var bb = ByteBuffer.allocate(3200).order(ByteOrder.LITTLE_ENDIAN)
    @Volatile var data = 0L; private set
    /** 보내는 쪽이 읽는 길. 자리를 정해 읽으므로 쓰는 자리를 건드리지 않고, 쓰기가 끝나 닫혀도 남는다 */
    val copy: ParcelFileDescriptor = fd.dup()

    init { full(ByteBuffer.wrap(wavHead(0)), 0) }

    private fun full(b: ByteBuffer, at: Long) { var p = at; while (b.hasRemaining()) p += ch.write(b, p) }

    fun write(s: ShortArray) {
        if (bb.capacity() < s.size * 2) bb = ByteBuffer.allocate(s.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        bb.clear()
        bb.asShortBuffer().put(s)
        bb.limit(s.size * 2)
        full(bb, WAV_HEAD + data)
        data += s.size * 2
    }
    fun mark() { full(ByteBuffer.wrap(wavHead(data)), 0); ch.force(false) }
    fun close() { try { mark() } finally { fd.close() } }
}

/** 파일의 소리를 자리로 읽는다 */
class PcmIn(private val fd: ParcelFileDescriptor) {
    private val ch = java.io.FileInputStream(fd.fileDescriptor).channel
    fun read(at: Long, b: ByteArray): Int = ch.read(ByteBuffer.wrap(b), WAV_HEAD + at) / 2 * 2
    fun close() = try { fd.close() } catch (_: Exception) { }
}
