package app.voicenotes.rectest

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ProtoTest {
    @Test fun 주소() {
        assertEquals("https://a-b-c.trycloudflare.com", readAddress(" https://A-b-c.trycloudflare.com/ \n").first)
        assertEquals("https://10.0.2.2:9443", readAddress("https://10.0.2.2:9443").first)
        for (bad in listOf("http://a.trycloudflare.com", "https://user@a.com", "https://a.com/login", "https://a.com?x=1", "안녕", "", "ftp://a.com", "https://localhost:8095", "javascript:alert(1)", "https://a.com\\@b.com")) {
            val (ok, why) = readAddress(bad)
            assertNull(bad, ok); assertNotNull(bad, why)
        }
        assertTrue(readAddress("https://github.com/x/y/releases/download/t/voice-notes.apk").second!!.contains("설치하는 QR"))
    }
    @Test fun 로그인_답() {
        assertEquals("abcdefghijklmnopqrstuvwxyz_-1", sessionOf(listOf("x=1", "__Host-vn=abcdefghijklmnopqrstuvwxyz_-1; Max-Age=1; Path=/; Secure; HttpOnly")))
        assertNull(sessionOf(listOf("__Host-vn=; Path=/")))
        assertEquals("비밀번호가 맞지 않아요.", loginError("<form><p class=\"e\" role=\"alert\">비밀번호가 맞지 않아요.</p></form>"))
    }
    private fun up(from: Int, vararg t: String) = JSONObject("""{"from":$from,"lines":[${t.joinToString(",") { "{\"speaker\":2,\"text\":\"$it\",\"tr\":null}" }}],"open":{"speaker":null,"text":"말"},"tentative":"하는 중"}""")
    @Test fun 글_이어_붙이기() {
        val l = Lines()
        l.update(up(0, "가", "나")); l.update(up(1, "나나", "다"))
        assertEquals(listOf("가", "나나", "다"), l.last(9).map { it.text })
        l.update(up(9, "빠짐")); assertEquals(3, l.size)
        assertEquals("말 하는 중", l.open); assertEquals("화자 2", l.last(1)[0].who); assertNull(l.last(1)[0].tr)
        l.update(JSONObject("""{"from":3,"lines":[{"speaker":1,"text":"Hi","tr":"안녕"}],"names":{"1":"가나"},"open":{},"tentative":null}"""))
        assertEquals(Line("가나", "Hi", "안녕", spk = 1), l.last(1)[0]); assertEquals("", l.open)
        l.update(up(0)); assertEquals(0, l.size)
    }
    @Test fun 임시_번역() {
        val l = Lines()
        l.update(JSONObject("""{"from":0,"lines":[{"speaker":1,"text":"a b","tr":"","tr_parts":[["가",false],["나",true]]},{"speaker":1,"text":"c","tr":"","tr_parts":[[null,true]]}],"open":{"speaker":1,"text":"d"},"tentative":"","draft":"라"}"""))
        assertEquals(Line("화자 1", "a b", "가 나", true, spk = 1), l.last(2)[0])
        assertEquals(Line("화자 1", "c", null, false, spk = 1), l.last(1)[0]); assertEquals("라", l.draft)
    }
    @Test fun 다른_기기의_녹음() {
        val live = """[{"id":"a","title":"가","mode":"notes","connected":false},{"id":"b","title":null,"mode":"translate","connected":true},{"id":"c","title":"다","mode":"notes","connected":true}]"""
        assertNull(onAir("[]", null))
        onAir(live, null)!!.let { assertEquals("b", it.id); assertEquals("", it.title); assertTrue(it.tr) }
        onAir(live, "b")!!.let { assertEquals("c", it.id); assertEquals(false, it.tr) }
        assertNull(onAir("""[{"id":"a","title":"가","mode":"notes","connected":true}]""", "a"))
    }
    @Test fun 함께_보는_상태() {
        val s = { x: String -> watchState(JSONObject("{$x}")) }
        assertEquals("실시간으로 보는 중", s(""""connected":true,"finishing":false,"record_only":false,"quiet":false"""))
        assertTrue(s(""""connected":false""").contains("끊겼어요")); assertTrue(s(""""connected":false,"finishing":true""").contains("마무리"))
        assertTrue(s(""""connected":true,"record_only":true,"quiet":true""").contains("소리만")); assertEquals("소리가 작아요", s(""""connected":true,"quiet":true"""))
    }
    @Test fun 차분하게_볼_말() {
        val l = Lines()
        l.update(JSONObject("""{"from":0,"lines":[{"speaker":1,"lang":"ja","text":"a b","tr":"가","tr_pending":true,"tr_parts":[["가",false],["나",true]]},{"speaker":1,"lang":"ja","text":"c","tr":"","tr_pending":true,"tr_parts":[["임시",true]]},
            {"speaker":1,"lang":"ko","text":"라","tr":"","tr_pending":false},{"speaker":1,"lang":"en","text":"d","tr":"","tr_pending":false}]}"""))
        assertEquals(listOf("가 나", "임시", null, null), l.last(9).map { it.tr })
        assertEquals(listOf("a b" to "가", "라" to null, "d" to null), settled(l.last(9)).map { it.text to it.tr })     // 통역하지 못한 말은 원문으로 남는다
        assertTrue(settled(l.last(9)).none { it.soft })
    }
    @Test fun 시작_주소() {
        assertEquals("/ws/stream?num_speakers=1&mode=translate&langs=ko,ja&glossary_on=1&light=0", startPath("translate", "ko,ja", true))
        assertEquals("/ws/stream?num_speakers=0&stt_langs=ko", startPath("notes", "ko", false))
    }
    @Test fun 끝부분만() { assertEquals("가 나", tail("가 나", 5)); assertEquals("… 다라 마", tail("가나 다라 마", 5)); assertEquals("… 나다", tail("가나다", 2)) }
    @Test fun 다시_붙기() {
        assertEquals(0L, retryWait(0)); assertEquals(1000L, retryWait(1)); assertEquals(5000L, retryWait(7)); assertEquals(15000L, retryWait(99))
    }
    @Test fun 기기_정보() {
        assertEquals("VoiceNotesAndroid/9 (SM-S928N; Android 16)", agentOf(9, "SM-S928N", "16"))
        assertEquals("VoiceNotesAndroid/9 (A B; Android ?)", agentOf(9, "A (한글;\n)B", ""))
        assertEquals("%EB%82%98%EC%9D%98%20S24%2B", nameHeader(" 나의 S24+ ")); assertEquals("", nameHeader(null))
        assertEquals(40, java.net.URLDecoder.decode(nameHeader("😀".repeat(50)), "UTF-8").let { it.codePointCount(0, it.length) })
    }
    @Test fun 내가_쓰는_언어() {
        assertEquals("ko", langsOf(listOf())); assertEquals("ko,ja,en,zh", langsOf(listOf("zh", "en", "ja"))); assertEquals("ko,zh", langsOf(listOf("ko", "zh", "xx")))
        assertEquals("한국어 · 일본어", langNames("ko,ja"))
    }
}
