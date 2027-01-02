package app.voicenotes.rectest

import android.app.AlertDialog
import android.text.InputType
import java.util.TimeZone

internal val WORK = setOf("queued", "transcribing", "summarizing")       // 멈출 수 있는 일

/** 녹음 하나에 일을 시키는 화면: 지난 녹음 보기와 목록. 일은 모두 노트북이 한다 */
abstract class ItemPage : Page() {
    protected var sending = false           // 단추를 눌러 답을 기다리는 중
    protected abstract fun load()

    /** 노트북에 일을 시키고 새 상태를 읽는다 */
    protected fun act(id: String, what: String, query: String = "", done: () -> Unit = {}, vararg form: Pair<String, String>) {
        if (sending) return
        sending = true
        draw()
        work({ net.ask("/api/recordings/$id/$what$query", "POST", net.form(*form)) }, { sending = false; draw(); tell("하지 못했어요", it); load() }) { sending = false; done(); if (!isFinishing) load() }
    }

    /** has: 요약이 이미 있나 (목록에서는 모른다: null) */
    protected fun summary(id: String, has: Boolean?, edited: Boolean) {
        if (sending) return
        sending = true
        draw()
        work({ engines(net.ask("/api/settings")) }, { sending = false; draw(); tell("하지 못했어요", it) }) { e ->
            sending = false
            draw()
            if (e == null) return@work tell("요약에 쓸 AI가 없어요", "노트북 화면의 [설정]에서 요약에 쓸 AI를 골라 주세요.")
            val note = if (edited) "\n\n직접 고친 요약이 새 요약으로 바뀌어요." else if (has == null) "\n\n이미 만든 요약이 있으면 새 요약으로 바뀌어요." else ""
            askTo(if (has == true) "요약을 다시 만들까요?" else "요약을 만들까요?", e.second + note, "만들기") {
                val tz = -TimeZone.getDefault().getOffset(System.currentTimeMillis()) / 60000
                act(id, "summary", "?what=both&tz=$tz&by=${e.first}")
            }
        }
    }

    /** 무엇을 공유할지 고른다 */
    protected fun share(n: Note) {
        val all = n.shares()
        if (all.isEmpty()) return tell("공유할 글이 없어요", "글이나 요약을 만든 뒤에 할 수 있어요.")
        AlertDialog.Builder(this).setTitle("무엇을 공유할까요?").setItems(all.map { it.first }.toTypedArray()) { _, i -> share(n.item.name(), all[i].second) }.setNegativeButton("닫기", null).show()
    }

    protected fun rename(x: Item) {
        val e = field(x.name(), InputType.TYPE_CLASS_TEXT).apply { setText(x.title); setSelection(text.length) }
        dialog("이름 바꾸기", null, e, "바꾸기") { act(x.id, "title", "", {}, "title" to e.text.toString()) }
    }

    protected fun redo(x: Item) {
        if (x.translate) return tell("번역 녹음은 아직 다시 받아쓸 수 없어요", "다시 받아쓰면 지금의 통역이 사라져서 막아 두었어요. 지금 있는 통역으로 요약은 만들 수 있어요.")
        askTo("처음부터 다시 받아쓸까요?", "노트북이 소리를 더 꼼꼼히 듣고 글을 새로 만들어요. 몇 분 걸리고, 그동안 노트북이 느려질 수 있어요. 앞의 글은 노트북에 보관하고, 요약은 다시 만들어야 해요.", "다시 받아쓰기") { act(x.id, "reprocess") }
    }

    protected fun toTrash(x: Item, done: () -> Unit) = askTo("휴지통으로 옮길까요?", "목록에서 사라져요. 휴지통에서 되살릴 수 있어요.", "옮기기") { act(x.id, "trash", done = { toast("휴지통으로 옮겼어요"); done() }) }

    protected fun wipe(x: Item, done: () -> Unit) = askTo("완전히 지울까요?", "노트북에서 이 녹음의 소리, 글, 통역, 요약이 모두 지워지고 되돌릴 수 없어요. 휴대폰에 남겨 둔 소리가 있으면 [설정]에서 따로 지워요.", "완전히 지우기") {
        if (!sending) {
            sending = true
            work({ net.ask("/api/recordings/${x.id}", "DELETE") }, { sending = false; tell("지우지 못했어요", it) }) { sending = false; toast("완전히 지웠어요"); done() }
        }
    }

    protected fun menu(x: Item, all: List<Pair<String, () -> Unit>>) {
        AlertDialog.Builder(this).setTitle(x.name()).setItems(all.map { it.first }.toTypedArray()) { _, i -> all[i].second() }.setNegativeButton("닫기", null).show()
    }
}
