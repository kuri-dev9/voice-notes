package app.voicenotes.rectest

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

class PastTest {
    private val seoul = ZoneId.of("Asia/Seoul")
    @Test fun 골라_보기() {
        val ko = Line("화자 1", "네", null, lang = "ko", spk = 1)
        val ja = Line("화자 2", "はい", "네", lang = "ja", spk = 2)
        val wait = Line("화자 2", "Hi", null, lang = "en", spk = 2)
        val old = Line("화자 1", "앞 녹음", null, spk = 1)
        assertEquals(listOf("모두 보기", "한국어로 한 말만", "일본어로 한 말만", "화자 1만", "화자 2만"), picks(listOf(ja, ko)).map { it.first })
        assertEquals(listOf(ja, wait), listOf(ko, ja, wait, old).filter { heard(it, Pick(), false) })
        assertEquals(4, listOf(ko, ja, wait, old).count { heard(it, Pick(), true) })
        assertTrue(heard(ko, Pick(lang = "ko"), false)); assertFalse(heard(ja, Pick(spk = 1), true))
    }
    @Test fun 목록() {
        val a = itemsOf("""[{"id":"a","title":null,"created_at":"2026-12-31T09:50:40.055218+00:00","duration":267.76,"status":"done","mode":"translate"},
            {"id":"b","title":"주간 회의","created_at":"2027-01-02T00:00:00","duration":null,"status":"summarizing","deleted_at":null},{"id":"c","created_at":"?","status":"error","deleted_at":"2027-01-01T00:00:00+00:00"}]""")
        assertEquals(listOf("b", "a", "c"), a.map { it.id })
        assertTrue(a[0].busy && a[2].deleted && a[1].translate && !a[1].deleted)
        assertEquals("주간 회의", a[0].name(seoul)); assertTrue(a[0].note(seoul).endsWith("요약을 만드는 중"))
        val now = Instant.parse("2026-12-31T12:00:00Z")
        assertEquals("12월 31일 오후 6:50", dayName(a[1].at, seoul, now)); assertEquals("2027년 1월 2일 오전 9:00", dayName(a[0].at, seoul, now))
        assertEquals("날짜를 모르는 녹음", a[2].name(seoul))
    }
    @Test fun 글과_요약() {
        val n = Note(JSONObject("""{"id":"a","status":"done","mode":"translate","speaker_names":{"5":"가나"},"summary_stale":true,"summary_error":null,"error":null,
            "lines":[{"speaker":5,"start":1.5,"end":2,"text":"はい","lang":"ja","tr":"네"},{"speaker":6,"start":3,"end":4,"text":"좋아요","lang":"ko","tr":null}],
            "summaries":{"brief":{"plain":"■ 결정","edited":true}}}"""))
        assertEquals(listOf(Line("가나", "はい", "네", lang = "ja", spk = 5, at = 1.5), Line("화자 6", "좋아요", null, lang = "ko", spk = 6, at = 3.0)), n.lines)
        assertTrue(n.stale && n.edited && n.hasSummary); assertEquals("■ 결정", n.brief); assertEquals("", n.detail + n.error + n.sumError)
        val old = Note(JSONObject("""{"id":"b","status":"done","transcript":"가\n\n나","summary_error":"멈춤","summary_fail":{"stopped":true}}"""))
        assertEquals(listOf("가", "나"), old.lines.map { it.text }); assertEquals("", old.sumError); assertFalse(old.hasSummary)
    }
    @Test fun 중요_표시와_찾기와_공유() {
        fun note(marks: String) = Note(JSONObject("""{"id":"a","title":"회의","status":"done","mode":"translate","marks":$marks,"lines":[{"speaker":1,"start":1.44,"text":"はい","lang":"ja","tr":"네"},
            {"speaker":2,"start":3.0,"text":"좋아요","lang":"ko","tr":null},{"speaker":2,"start":9.0,"text":"끝","lang":"ko","tr":null}],"summaries":{"brief":{"plain":"요약이에요"}}}"""))
        assertEquals(listOf(false, true, false), note("[8.9]").lines.map { it.star }); assertEquals(listOf(true, false, true), note("[0.2,1.5,100]").lines.map { it.star })      // 쉬는 중이면 바로 앞의 말
        val n = note("[3.5,4.8]"); assertEquals(listOf(1.44, 3.5, 4.8), n.toggled(n.lines[0])); assertEquals(listOf<Double>(), n.toggled(n.lines[1]))
        assertEquals(listOf("간략 요약", "통역", "원문"), n.shares().map { it.first }); assertTrue(n.shares()[1].second, n.shares()[1].second.startsWith("회의\n") && n.shares()[1].second.endsWith("[화자 1] 네\n★ [화자 2] 좋아요\n[화자 2] 끝"))
        assertTrue("[화자 1] はい" in n.shares()[2].second); assertEquals(listOf<Pair<String, String>>(), Note(JSONObject("""{"id":"b","status":"recorded","marks":[1]}""")).shares())
        assertEquals(-1, starOf(listOf(Line("", "시각 없음", null)), 3.0))
        val h = hitsOf("""[{"id":"a","where":"line","at":65.0,"text":"예산"},{"id":"b","where":"title","at":null,"text":"예산 회의"},{"id":"c","where":"summary","at":null,"text":"예산"}]""")
        assertEquals(listOf("1:05 예산", "", "요약: 예산"), h.map { it.line() }); assertEquals(listOf(65.0, -1.0, -1.0), h.map { it.at })
        assertEquals(listOf(1.5, 30.0), Job.of(Job("u", "n", "notes", "ko").apply { marks = listOf(1.5, 30.0) }.json()).marks)
    }
    @Test fun 요약할_AI() {
        assertNull(engines("""{"order":[]}""")); assertNull(engines("{}"))
        val (by, t) = engines("""{"order":[{"backend":"claude","name":"Claude","company":"Anthropic"},{"backend":"ollama","name":"gemma4","company":null,"remote":false}]}""")!!
        assertEquals("claude,ollama", by); assertTrue(t, "Anthropic" in t && "gemma4" in t)
        assertTrue("밖으로 나가지 않아요" in engines("""{"order":[{"backend":"ollama","name":"gemma4","remote":false}]}""")!!.second)
        assertFalse("밖으로 나가지 않아요" in engines("""{"order":[{"backend":"ollama","name":"gemma4","remote":true}]}""")!!.second)
    }
    @Test fun 휴대폰에서_지워도_되나() {
        val c = Clear("a", "content://x/1", 32000L * 10, false)
        fun at(s: String) = holds(JSONObject(s), c)
        assertTrue(at("""{"id":"a","status":"done","duration":10.0}""")); assertTrue(at("""{"id":"a","status":"recorded","duration":9.9}"""))
        assertFalse(at("""{"id":"a","status":"done","duration":9.0}""")); assertFalse(at("""{"id":"a","status":"finishing","duration":10.0}"""))
        assertFalse(at("""{"id":"a","status":"done","duration":null}""")); assertFalse(at("""{"id":"b","status":"done","duration":10.0}""")); assertFalse(at("{}"))
        assertTrue(holds(JSONObject("""{"id":"a","status":"converting"}"""), c.copy(up = true)))
        for (gone in listOf("true", "\"2026-12-31T00:00:00+00:00\"")) for (up in listOf(true, false)) assertFalse(holds(JSONObject("""{"id":"a","status":"done","duration":10.0,"audio_deleted":$gone}"""), c.copy(up = up)))
        assertTrue(at("""{"id":"a","status":"done","duration":10.0,"audio_deleted":null}"""))
        assertEquals(listOf(c, c.copy(up = true)), clearsOf(clearsText(listOf(c, c.copy(up = true))))); assertEquals("24MB", fmtSize(23_900_000)); assertEquals("1MB 미만", fmtSize(10))
    }
    @Test fun 새_버전() {
        val at = "https://github.com/a/b/releases/download/"
        fun rel(tag: String, url: String = "$at$tag/voice-notes-test.apk", sha: String = "a".repeat(64), name: String = "voice-notes-test.apk", draft: Boolean = false) =
            """{"tag_name":"$tag","draft":$draft,"assets":[{"name":"x.sha256"},{"name":"$name","size":10,"digest":"sha256:$sha","browser_download_url":"$url"}]}"""
        fun of(vararg r: String) = newest(r.joinToString(",", "[", "]"), 6, at)?.code
        assertEquals(10, of(rel("android-test-9"), rel("android-test-10"), rel("v99"), rel("windows-test-50")))
        assertNull(of(rel("android-test-6"), rel("android-test-5"))); assertNull(of())
        assertNull(of(rel("android-test-7", url = "https://evil.example/voice-notes-test.apk"), rel("android-test-7", sha = "x"), rel("android-test-7", name = "b.apk"), rel("android-test-7", draft = true), rel("android-test-7x"), """{"tag_name":"android-test-8","assets":[]}"""))
    }
    @Test fun 까닭() {
        assertEquals("안 돼요", detailOf("""{"detail":"안 돼요"}""")); assertEquals("덜 옴", detailOf("""{"detail":{"received":1,"message":"덜 옴"}}"""))
        assertNull(detailOf("<html>")); assertNull(detailOf("{}"))
    }
}
