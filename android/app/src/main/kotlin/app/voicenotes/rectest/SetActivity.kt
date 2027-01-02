package app.voicenotes.rectest

import android.net.Uri
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.CheckBox

/** 설정: 연결, 언어, 휴대폰에 남은 소리, 마이크, 새 버전 */
class SetActivity : Page() {
    private var left: List<Triple<String, Long, Boolean>>? = null       // 휴대폰에 남은 소리
    private var checking = false

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        setContentView(R.layout.settings)
        bars(R.id.nav)
        nav(R.id.navSet)
        set(R.id.title, "설정")
        on(R.id.back) { finish() }
        on(R.id.forget) {
            if (net.origin == null) finish()
            else askTo("연결을 바꿀까요?", "이 휴대폰에 저장한 로그인을 지워요. 노트북 화면의 QR을 다시 찍고 비밀번호를 넣으면 연결돼요.", "바꾸기") { net.forget(); finish() }
        }
        on(R.id.langs) { askLangs {} }
        on(R.id.view) { chooseView() }
        on(R.id.pace) { choosePace() }
        on(R.id.size) { chooseSize() }
        v<CheckBox>(R.id.keep).apply { isChecked = store.keep; setOnCheckedChangeListener { _, x -> store.keep = x } }
        v<CheckBox>(R.id.mic).apply { isChecked = Live.otherMic; setOnCheckedChangeListener { _, x -> Live.otherMic = x } }
        on(R.id.clean) { clean() }
        on(R.id.battery) { appInfo() }
        on(R.id.report) { copy(store.lastReport) }
        on(R.id.version) { check() }
        set(R.id.ver, "시험판 ${packageManager.getPackageInfo(packageName, 0).versionName?.removePrefix("test-")}")
    }
    private fun on(id: Int, f: () -> Unit) = v<View>(id).setOnClickListener { f(); draw() }

    override fun onStart() { super.onStart(); tick.run() }
    override fun onStop() { ui.removeCallbacks(tick); super.onStop() }
    private val tick = object : Runnable {
        override fun run() { draw(); work({ store.left() }) { left = it; draw() }; ui.postDelayed(this, 3000) }
    }

    override fun draw() {
        val origin = net.origin
        val ready = origin != null && net.auth() != null
        set(R.id.link, if (origin == null) "아직 연결하지 않았어요" else if (ready) "연결돼 있어요" else "로그인이 풀렸어요")
        set(R.id.linkNote, if (origin == null) "홈에서 노트북 QR을 찍어요." else (Uri.parse(origin).host ?: "") + if (ready) "" else "\n홈에서 비밀번호를 넣어 주세요.")
        v<Button>(R.id.forget).apply { text = if (origin == null) "홈에서 연결하기" else "연결 바꾸기"; isEnabled = Live.state == State.IDLE }
        set(R.id.view, "번역 화면에 보일 말: ${VIEWS[store.view].first}  ▾")
        set(R.id.size, "글자 크기: ${SIZES[store.size].first}  ▾")
        set(R.id.pace, "나오는 속도: ${paceName(store.calm)}  ▾")
        show(R.id.report, store.lastReport.isNotEmpty())
        set(R.id.langNote, langNames(store.langs))
        v<View>(R.id.langs).isEnabled = Live.state == State.IDLE
        val l = left
        val only = l?.count { !it.third } ?: 0
        set(R.id.keepNote, if (l == null) "세는 중이에요" else if (l.isEmpty()) "휴대폰에 남은 소리가 없어요." else "휴대폰에 남은 소리 ${l.size}개, ${fmtSize(l.sumOf { it.second })}" + if (only > 0) " (노트북에 없는 것 ${only}개)" else "")
        show(R.id.clean, !l.isNullOrEmpty())
        v<View>(R.id.clean).isEnabled = Live.state == State.IDLE
        v<Button>(R.id.version).apply { isEnabled = !checking && !Up.busy && Live.state == State.IDLE; text = if (checking) "확인하는 중" else "새 버전 확인" }
    }

    /** 새 버전이 있으면 홈에 알림 카드가 나온다 */
    private fun check() {
        if (checking) return
        checking = true
        Up.note = null
        work({ findUpdate(this) }, { checking = false; draw(); tell("새 버전 확인", it) }) {
            checking = false
            draw()
            if (it == null) toast("지금 쓰는 것이 가장 새 버전이에요.") else { Up.top = true; finish() }
        }
    }

    private fun clean() {
        val all = left ?: return
        val only = all.count { !it.third }
        askTo("휴대폰에 남은 소리를 지울까요?", "${all.size}개, ${fmtSize(all.sumOf { it.second })}를 지워요. 노트북에 있는 녹음은 그대로예요." +
            if (only > 0) "\n\n이 가운데 ${only}개는 노트북에 다 보냈는지 확인되지 않았어요. 지우면 되돌릴 수 없어요." else "", "지우기") {
            if (Live.state != State.IDLE) return@askTo
            store.job?.let { j -> if (j.state != "DONE" && all.any { it.first == j.uri }) store.job = null }
            work({ all.count { !store.erase(it.first) } to store.left() }) { (bad, now) -> left = now; draw(); if (bad > 0) tell("다 지우지 못했어요", "${bad}개가 남았어요. 다시 눌러 주세요.") else toast("휴대폰에서 지웠어요") }
        }
    }
}
