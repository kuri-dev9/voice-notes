// voice-notes 메뉴 막대 앱: 상태를 보여 주고 vn.sh로 켜고 끈다. 앱을 종료해도 서버는 그대로다.
import AppKit
import ServiceManagement
import UserNotifications

/// 상태마다 아이콘의 모양이 다르다 (색만으로 나누지 않는다)
enum State: Equatable {
    case off, moving(String), ready, recording, processing(String), error(String)

    var icon: String {
        switch self {
        case .off: return "power"
        case .moving: return "hourglass"
        case .ready: return "captions.bubble"
        case .recording: return "record.circle.fill"
        case .processing: return "gearshape.2"
        case .error: return "exclamationmark.triangle.fill"
        }
    }
    var text: String {
        switch self {
        case .off: return "꺼짐"
        case .moving(let s), .processing(let s): return s
        case .ready: return "준비됨"
        case .recording: return "녹음 중"
        case .error(let s): return s
        }
    }
}

/// 메뉴 맨 위의 두 가지. 꺼져 있으면 켜고, 준비되면 이어서 한다
enum Want { case mac, phone }

final class App: NSObject, NSApplicationDelegate, NSMenuDelegate, UNUserNotificationCenterDelegate {
    let server = Server(root: UserDefaults.standard.string(forKey: "root") ?? Bundle.main.object(forInfoDictionaryKey: "VNRoot") as? String ?? "")
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    let menu = NSMenu()
    lazy var phone = PhoneWindow(app: self)
    private(set) var state = State.moving("확인하는 중")
    private(set) var up = false
    private(set) var moving: String?     // 하는 중인 일
    private var failed: String?          // 켜거나 끄지 못한 까닭
    private var misses = 0, unusable = 0 // 한 번 답이 없다고 바로 바꾸지 않는다
    private var asked = Date.distantPast, asking = false
    private var menuOpen = false
    private var lastURL: String?
    private(set) var want: Want?         // 서버가 준비되면 할 일
    private var wantUntil = Date.distantFuture, repaired = false
    private var awake: NSObjectProtocol? // 맥이 저절로 잠들지 않게
    private var startWhenKnown = false   // 로그인할 때 저절로 켜졌다: 서버가 꺼져 있으면 켠다

    func applicationDidFinishLaunching(_ n: Notification) {
        // 앱 폴더를 새로 만들었으면(./vn.sh app) 골라 둔 옛 폴더보다 새 폴더가 먼저다
        let built = Bundle.main.object(forInfoDictionaryKey: "VNRoot") as? String ?? ""
        if UserDefaults.standard.string(forKey: "built") != built {
            UserDefaults.standard.set(built, forKey: "built")
            UserDefaults.standard.removeObject(forKey: "root")
            server.root = built
        }
        menu.delegate = self
        menu.autoenablesItems = false
        item.menu = menu
        UNUserNotificationCenter.current().delegate = self
        lastURL = server.readyURL
        markRunning()
        let login = NSAppleEventManager.shared().currentAppleEvent?.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue == OSType(keyAELaunchedAsLogInItem)
        startWhenKnown = SMAppService.mainApp.status == .enabled && (login || ProcessInfo.processInfo.systemUptime < 600)
        draw()
        look()
        if CommandLine.arguments.contains("--phone") { showPhone() }  // 앱을 새것으로 바꿀 때 열려 있던 QR 창을 다시 연다
        let t = Timer(timeInterval: 2, repeats: true) { [weak self] _ in self?.look() }
        t.tolerance = 1
        RunLoop.main.add(t, forMode: .common)
    }

    /// 이미 떠 있는데 앱을 또 열면 메뉴를 펼친다 (Dock에 없어서 아무 일도 없는 것처럼 보이지 않게)
    func applicationShouldHandleReopen(_ a: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { item.button?.performClick(nil) }
        return true
    }

    func applicationWillTerminate(_ n: Notification) {
        try? FileManager.default.removeItem(atPath: server.root + "/data/menubar.pid")
    }

    /// vn.sh의 터널 감시가 이 파일을 보고 같은 알림을 두 번 띄우지 않는다
    private func markRunning() {
        guard server.exists else { return }
        try? FileManager.default.createDirectory(atPath: server.root + "/data", withIntermediateDirectories: true)
        try? "\(ProcessInfo.processInfo.processIdentifier)\n".write(toFile: server.root + "/data/menubar.pid", atomically: true, encoding: .utf8)
    }

    // ---------- 상태 ----------
    // 파일은 2초마다, 웹 서버에는 보고 있거나 켜고 끄는 중이면 2초, 아니면 10초마다 묻는다
    func look() {
        watchURL()
        keepAwake()
        let gap = menuOpen || phone.isVisible || want != nil || moving != nil || misses == 1 ? 1.5 : 10
        if server.exists && !asking && Date().timeIntervalSince(asked) >= gap {
            asking = true
            asked = Date()
            server.health { [self] ok, usable in
                asking = false
                misses = ok ? 0 : misses + 1
                if ok { up = true } else if misses >= 2 || !up { up = false }
                unusable = ok && !usable ? unusable + 1 : 0
                if ok && moving == nil && usable { failed = nil }
                if startWhenKnown && moving == nil {
                    if ok { startWhenKnown = false } else if misses >= 2 { startWhenKnown = false; start() }
                }
                goOn(usable)
                draw()
            }
        }
        draw()
    }

    /// 외부 주소를 켜 두었거나 녹음·처리하는 동안은 맥이 저절로 잠들지 않게 한다 (잠들면 휴대폰 녹음이 끊긴다).
    /// 화면은 평소처럼 꺼진다. 덮개를 닫으면 잠든다. 앱을 종료하면 풀린다
    private func keepAwake() {
        let need = server.exists && (server.tunnelOn || (up && server.work != .none))
        if need && awake == nil {
            awake = ProcessInfo.processInfo.beginActivity(options: [.idleSystemSleepDisabled, .automaticTerminationDisabled], reason: "voice-notes 외부 주소·녹음")
        } else if !need, let a = awake {
            ProcessInfo.processInfo.endActivity(a)
            awake = nil
        }
    }

    // ---------- 두 가지 방법 ----------
    @objc func useMac() { begin(.mac) }
    @objc func usePhone() { begin(.phone) }

    private func begin(_ w: Want) {
        guard moving == nil, want == nil else { return }
        want = w
        wantUntil = .distantFuture
        repaired = false
        if w == .phone && server.hasPassword { phone.show() }  // 기다리는 동안 무엇을 하는지 창에서 보여 준다
        if up { asked = .distantPast; look() } else { start() }
    }

    /// 서버가 답하면 하려던 일을 이어서 한다
    private func goOn(_ usable: Bool) {
        guard let w = want, moving == nil else { return }
        guard up && misses == 0 else {
            if misses >= 2 && wantUntil == .distantFuture { start() }  // 켜진 줄 알았는데 꺼져 있었다
            else if Date() > wantUntil {
                want = nil
                failed = "켰는데 화면이 답하지 않아요"
                tell("화면이 아직 답하지 않아요", "잠시 뒤 메뉴에서 다시 눌러 주세요. 그래도 안 되면 [끄기] 다음 [켜기]를 눌러 보세요.")
            }
            return
        }
        // 맥을 다시 켠 뒤처럼 화면만 떠 있고 받아쓰기를 켤 수 없으면 한 번 바로잡는다 (녹음·처리 중이면 그대로 둔다)
        if !usable && !repaired && server.work == .none { repaired = true; start(); return }
        want = nil
        switch w {
        case .mac: openPage()
        case .phone: server.tunnelOn ? showPhone() : openTunnel()
        }
    }

    private func now() -> State {
        if !server.exists { return .error("voice-notes 폴더를 찾을 수 없어요") }
        if let m = moving { return .moving(m == Self.starting ? server.step ?? m : m) }
        if want != nil && !up { return .moving("화면을 기다리는 중") }
        if up {
            switch server.work {
            case .recording: return .recording
            case .processing(let s): return .processing(s)
            case .none: break
            }
            if unusable >= 2 { return .error("받아쓰기 프로그램을 켤 수 없어요") }
            if let f = failed { return .error(f) }
            return .ready
        }
        if misses == 0 && failed == nil { return .moving("확인하는 중") }
        return failed.map { .error($0) } ?? .off
    }

    func draw() {
        let s = now()
        if s != state || item.button?.image == nil {
            state = s
            let img = NSImage(systemSymbolName: s.icon, accessibilityDescription: "voice-notes: " + s.text)
            img?.isTemplate = true
            item.button?.image = img
            item.button?.toolTip = "voice-notes: " + s.text
            var word = ""  // 기다리는 동안에는 아이콘 옆에 글자도
            if case .moving = s, moving != nil || want != nil { word = moving?.contains("끄는") == true ? " 끄는 중" : " 켜는 중" }
            item.button?.title = word
            item.button?.imagePosition = word.isEmpty ? .imageOnly : .imageLeading
        }
        if menuOpen { fill() }
        phone.draw()
    }

    // ---------- 메뉴 ----------
    func menuWillOpen(_ m: NSMenu) { menuOpen = true; look() }
    func menuDidClose(_ m: NSMenu) { menuOpen = false; shown = "" }
    func menuNeedsUpdate(_ m: NSMenu) { shown = ""; fill() }

    private var shown = ""
    private func fill() {
        let on = up || moving != nil, tunnel = server.tunnelOn, auto = SMAppService.mainApp.status
        let key = "\(state)|\(up)|\(tunnel)|\(server.tunnelURL ?? "")|\(server.tunnel?.open == true)|\(auto.rawValue)|\(server.exists)|\(want == nil)|\(moving == nil)|\(unusable >= 2)"
        if key == shown { return }  // 열어 둔 메뉴는 바뀐 것이 있을 때만 다시 그린다
        shown = key
        menu.removeAllItems()
        let idle = moving == nil && want == nil
        if server.exists {
            big("웹페이지 열기", up ? "이 맥의 브라우저로 열어요" : "켜고, 이 맥의 브라우저로 열어요", "laptopcomputer", idle ? #selector(useMac) : nil)
            big("휴대폰에서 접속", tunnel ? "QR을 보여 줘요" : up ? "외부 주소를 켜고 QR을 보여 줘요" : "켜고, 외부 주소와 QR을 보여 줘요", "iphone", idle ? #selector(usePhone) : nil)
            menu.addItem(.separator())
        }
        let head = add("지금: " + state.text, nil)
        head.image = NSImage(systemSymbolName: state.icon, accessibilityDescription: nil)
        if !server.exists {
            add("폴더를 옮겼으면 새 위치를 골라 주세요", nil)
            add("voice-notes 폴더 고르기…", #selector(pickFolder))
        } else {
            if tunnel {
                add(server.tunnelURL == nil ? "외부 주소: 새 주소를 받는 중" : server.tunnel?.open == false ? "외부 주소: 준비하는 중" : "외부 주소: 켜짐 (비밀번호로 열려요)", nil).image = NSImage(systemSymbolName: "globe", accessibilityDescription: nil)
            }
            if case .error = state { add("자세한 기록 보기", #selector(openLog)) }
            if up && unusable >= 2 { add("받아쓰기 프로그램 다시 켜기", idle ? #selector(fixWorker) : nil) }
            menu.addItem(.separator())
            if tunnel { add("외부 주소 끄기", up && idle ? #selector(closeTunnel) : nil) }
            add(up ? (tunnel ? "끄기 (외부 주소도 함께)" : "끄기") : "켜기", idle ? (up ? #selector(stop) : #selector(start)) : nil)
        }
        menu.addItem(.separator())
        let login = add("맥을 켤 때 자동 실행 (서버도 켜요)", #selector(toggleLogin))
        login.state = auto == .enabled ? .on : auto == .requiresApproval ? .mixed : .off
        add(on ? "앱만 종료 (서버는 계속 켜져 있어요)" : "앱 종료", #selector(quit), "q")
    }

    @discardableResult
    private func add(_ title: String, _ act: Selector?, _ key: String = "") -> NSMenuItem {
        let i = NSMenuItem(title: title, action: act, keyEquivalent: key)
        i.target = self
        i.isEnabled = act != nil
        menu.addItem(i)
        return i
    }

    /// 맨 위의 큰 항목: 굵은 이름 아래에 누르면 무엇을 하는지
    private func big(_ title: String, _ sub: String, _ icon: String, _ act: Selector?) {
        let i = add(title, act), on = act != nil
        let t = NSMutableAttributedString(string: title + "\n", attributes: [.font: NSFont.systemFont(ofSize: 15, weight: .semibold), .foregroundColor: on ? NSColor.labelColor : .disabledControlTextColor])
        t.append(NSAttributedString(string: sub, attributes: [.font: NSFont.systemFont(ofSize: 11), .foregroundColor: on ? NSColor.secondaryLabelColor : .disabledControlTextColor]))
        i.attributedTitle = t
        i.image = NSImage(systemSymbolName: icon, accessibilityDescription: nil)?.withSymbolConfiguration(.init(pointSize: 20, weight: .regular))
    }

    // ---------- 켜고 끄기 ----------
    private static let starting = "켜는 중 (처음에는 몇 분 걸려요)"
    private func run(_ args: [String], _ what: String, done: @escaping (Bool, String) -> Void) {
        guard moving == nil else { return }
        moving = what
        draw()
        server.run(args) { [self] ok, text in
            moving = nil
            asked = .distantPast
            done(ok, text)
            look()
        }
    }

    @objc func start() {
        failed = nil
        run(["start", "--local"], Self.starting) { [self] ok, text in
            misses = 0
            wantUntil = Date().addingTimeInterval(60)
            if !ok { want = nil; failed = "켜지 못했어요"; phone.close(); tell("voice-notes를 켜지 못했어요", text) }
        }
    }

    @objc func stop() {
        let now: String
        switch server.work {
        case .recording: now = "녹음하거나 마무리하는 중"
        case .processing(let s): now = s
        case .none: now = ""
        }
        if !now.isEmpty && !ask("지금 \(now)이에요. 그래도 끌까요?", "끄면 하던 일이 끊겨요. 이미 저장된 녹음과 글은 남아요.", "끄기") { return }
        failed = nil
        run(["stop"], "끄는 중") { [self] ok, text in
            if ok { up = false; misses = 2 } else { failed = "끄지 못했어요"; tell("voice-notes를 끄지 못했어요", text) }
        }
    }

    @objc func fixWorker() {
        run(["manager", "restart"], "받아쓰기 프로그램을 준비하는 중") { [self] _, _ in unusable = 0 }
    }

    // ---------- 외부 주소 ----------
    @objc func closeTunnel() {
        if server.work == .recording && !ask("지금 녹음 중이에요. 외부 주소를 끌까요?", "휴대폰으로 녹음하고 있다면 거기서 끊겨요. 이 맥에서 하는 녹음은 그대로예요.", "외부 주소 끄기") { return }
        run(["tunnel", "stop"], "외부 주소를 끄는 중") { [self] ok, text in
            lastURL = nil
            if !ok { tell("외부 주소를 끄지 못했어요", text) }
        }
    }

    /// 비밀번호가 없으면 켜지 않고 설정 화면으로 보낸다 (vn.sh도 한 번 더 막는다)
    func openTunnel() {
        guard server.hasPassword else {
            if ask("먼저 비밀번호를 정해 주세요", "휴대폰은 비밀번호로만 열 수 있어요. 설정 화면에서 정한 뒤 [휴대폰에서 접속]을 다시 눌러 주세요.", "설정 화면 열기") { openPassword() }
            return
        }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }  // 주소가 바뀌면 알리려고
        lastURL = nil
        run(["tunnel", "start"], "외부 주소를 켜는 중") { [self] ok, text in
            if server.tunnelURL != nil { showPhone() }
            else { tell(server.tunnelOn ? "아직 주소를 받지 못했어요" : "외부 주소를 켜지 못했어요", server.tunnelOn ? "Cloudflare가 잠시 막았을 수 있어요. 저절로 다시 해 보고, 받으면 QR 창에 나와요." : text) }
        }
    }

    func openPassword() { NSWorkspace.shared.open(URL(string: server.page.absoluteString + "#settings-phone")!) }

    /// 켜 둔 동안 주소가 바뀌면 알린다. 직접 끄고 켠 것은 알리지 않는다
    private func watchURL() {
        guard let url = server.readyURL else {
            if !server.tunnelOn { lastURL = nil }
            return
        }
        if let old = lastURL, old != url, moving == nil {
            phone.changed = true
            notify("주소가 바뀌었어요. QR을 다시 찍어 주세요", "누르면 새 QR이 나와요.")
        }
        lastURL = url
    }

    private func notify(_ title: String, _ body: String) {
        let c = UNMutableNotificationContent()
        c.title = title
        c.body = body
        c.sound = .default
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "url", content: c, trigger: nil))
    }
    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification, withCompletionHandler h: @escaping (UNNotificationPresentationOptions) -> Void) { h([.banner, .sound]) }
    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse, withCompletionHandler h: @escaping () -> Void) {
        DispatchQueue.main.async { self.showPhone(); h() }
    }

    // ---------- 나머지 메뉴 ----------
    @objc func openPage() { NSWorkspace.shared.open(server.page) }
    @objc func showPhone() { phone.show() }
    @objc func openLog() { NSWorkspace.shared.open(URL(fileURLWithPath: server.logPath)) }
    @objc func quit() { NSApp.terminate(nil) }

    @objc func pickFolder() {
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.message = "옮긴 voice-notes 폴더를 골라 주세요 (안에 vn.sh가 있어요)"
        NSApp.activate(ignoringOtherApps: true)
        guard p.runModal() == .OK, let path = p.url?.path else { return }
        guard FileManager.default.isReadableFile(atPath: path + "/vn.sh") else { tell("voice-notes 폴더가 아니에요", "안에 vn.sh가 있는 폴더를 골라 주세요."); return }
        UserDefaults.standard.set(path, forKey: "root")
        server.root = path
        misses = 0
        asked = .distantPast
        markRunning()
        look()
    }

    @objc func toggleLogin() {
        let s = SMAppService.mainApp
        do {
            if s.status == .enabled { try s.unregister() } else if s.status != .requiresApproval { try s.register() }
        } catch { tell("자동 실행을 바꾸지 못했어요", error.localizedDescription); return }
        if s.status == .requiresApproval {
            tell("허용이 필요해요", "[시스템 설정] → [일반] → [로그인 항목]에서 Voice Notes를 켜 주세요.")
            SMAppService.openSystemSettingsLoginItems()
        }
    }

    // ---------- 묻고 알리기 ----------
    private func alert(_ title: String, _ text: String, _ buttons: [String]) -> Bool {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        buttons.forEach { a.addButton(withTitle: $0) }
        NSApp.activate(ignoringOtherApps: true)
        return a.runModal() == .alertFirstButtonReturn
    }
    func ask(_ title: String, _ text: String, _ yes: String) -> Bool { !alert(title, text, ["취소", yes]) }  // Enter는 취소
    func tell(_ title: String, _ text: String) { _ = alert(title, text, ["확인"]) }
}
