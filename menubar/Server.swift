// voice-notes 폴더를 살펴보고 vn.sh를 부른다. 서버의 구조나 로그인 규칙은 모른다.
import Foundation

final class Server {
    var root: String
    init(root: String) { self.root = root }

    // ---------- 살펴보기 ----------
    // 웹 서버에는 /health와, 녹음 중일 때 번역 화면인지(/api/stream)만 묻는다(둘 다 받아쓰기 프로그램을 켜지 않는다). 녹음·처리 중인지는 data/meta.json이 바뀌었을 때만 읽는다
    var exists: Bool { FileManager.default.isReadableFile(atPath: root + "/vn.sh") }
    var port: Int { Int(env("VOICE_NOTES_PORT") ?? "") ?? 8095 }
    var page: URL { URL(string: "http://localhost:\(port)/")! }
    var hasPassword: Bool { read("data/auth.json")?.contains("\"hash\"") ?? false }
    /// 외부 주소를 켜 두었나 (주소를 새로 받는 중 포함)
    var tunnelOn: Bool { alive("/tmp/vn_cf_tunnel.pid") || alive("/tmp/vn_cf_watch.pid") }
    /// 지금 외부 주소. 맥을 다시 켜면 파일만 남을 수 있어 터널이 살아 있을 때만
    var tunnelURL: String? { tunnel?.url }
    /// open: vn.sh가 그 주소로 실제로 열리는 것을 확인했나. sec: 주소를 받은 지 몇 초
    var tunnel: (url: String, open: Bool, sec: Int)? {
        guard alive("/tmp/vn_cf_tunnel.pid"), let d = read("data/tunnel.json")?.data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return nil }
        guard let url = j["url"] as? String else { return nil }
        let at = j["at"] as? Double ?? 0
        return (url, j["open"] as? Bool ?? true, max(0, Int(Date().timeIntervalSince1970 - at)))
    }

    /// QR을 보여 줄 주소: 열리는 것을 확인했거나, 오래(90초) 기다렸으면 그냥 보여 준다
    var readyURL: String? { tunnel.flatMap { $0.open || $0.sec >= 90 ? $0.url : nil } }

    enum Work: Equatable {
        case none, recording, finishing, processing(String)
        /// 소리를 받거나 저장하는 중 (끊기면 안 되는 일)
        var live: Bool { self == .recording || self == .finishing }
    }
    /// 지금 녹음. translate: 번역 화면에서 시작했나 (도중에 화면을 바꾼 것은 meta.json에 없어 translating으로 묻는다)
    private(set) var recording: (id: String, translate: Bool)?
    private var metaAt: Date?
    private var metaWork = Work.none
    var work: Work {
        let path = root + "/data/meta.json"
        guard let at = (try? FileManager.default.attributesOfItem(atPath: path))?[.modificationDate] as? Date else { recording = nil; return .none }
        if at == metaAt { return metaWork }
        guard let d = FileManager.default.contents(atPath: path),
              let list = try? JSONSerialization.jsonObject(with: d) as? [[String: Any]] else { return metaWork }  // 쓰는 도중이면 다음에 다시
        let now = Set(list.compactMap { $0["status"] as? String })
        metaAt = at
        recording = list.filter { $0["status"] as? String == "recording" }.compactMap { i in (i["id"] as? String).map { ($0, i["mode"] as? String == "translate") } }.max { $0.0 < $1.0 }
        metaWork = now.contains("recording") ? .recording : now.contains("finishing") ? .finishing
            : now.contains("summarizing") ? .processing("요약하거나 번역하는 중")
            : !now.isDisjoint(with: ["queued", "transcribing", "converting"]) ? .processing("글을 만드는 중") : .none
        return metaWork
    }

    private let web: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 4
        c.connectionProxyDictionary = [:]
        return URLSession(configuration: c)
    }()
    /// (웹 서버가 답하나, 받아쓰기 프로그램을 쓸 수 있나)
    func health(_ done: @escaping (Bool, Bool) -> Void) {
        web.dataTask(with: URL(string: "http://127.0.0.1:\(port)/health")!) { d, _, _ in
            let j = d.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            let w = j?["worker"] as? [String: Any]
            DispatchQueue.main.async { done(w != nil, w?["usable"] as? Bool ?? false) }
        }.resume()
    }

    /// 이 녹음이 지금 번역 화면인가. 모르면 nil
    func translating(_ id: String, _ done: @escaping (Bool?) -> Void) {
        web.dataTask(with: URL(string: "http://127.0.0.1:\(port)/api/stream/")!.appendingPathComponent(id)) { d, _, _ in
            let j = d.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async { done(j?["alive"] as? Bool == true ? j?["translate"] is [Any] : nil) }
        }.resume()
    }

    private func read(_ name: String) -> String? { try? String(contentsOfFile: root + "/" + name, encoding: .utf8) }
    private func env(_ key: String) -> String? {
        read(".env")?.split(separator: "\n").last { $0.hasPrefix(key + "=") }.map { $0.dropFirst(key.count + 1).trimmingCharacters(in: .whitespaces) }
    }
    private func alive(_ file: String) -> Bool {
        guard let s = try? String(contentsOfFile: file, encoding: .utf8), let pid = Int32(s.trimmingCharacters(in: .whitespacesAndNewlines)), pid > 1 else { return false }
        return kill(pid, 0) == 0
    }

    // ---------- vn.sh 부르기 ----------
    var logPath: String { root + "/data/menubar.log" }
    private var ranFrom: UInt64 = 0

    /// 켜는 동안 지금 하는 일 (vn.sh가 적은 마지막 단계)
    var step: String? {
        guard let f = FileHandle(forReadingAtPath: logPath) else { return nil }
        defer { try? f.close() }
        try? f.seek(toOffset: ranFrom)
        let text = String(decoding: (try? f.readToEnd()) ?? Data(), as: UTF8.self)
        let steps = [("[2/3]", "화면을 켜는 중 (처음에는 몇 분 걸려요)"), ("워커 패키지 설치", "받아쓰기 프로그램을 설치하는 중"), ("[1/3]", "받아쓰기 프로그램을 준비하는 중"), ("창이 뜨면 안내대로", "Docker를 켜는 중 (창이 뜨면 안내대로 눌러 주세요)")]
        return steps.first { text.contains($0.0) }?.1
    }

    /// vn.sh를 새 세션에서 돌린다: 앱을 종료해도 하던 일과 켠 서버가 끝나지 않는다. done(성공, 마지막 글)
    func run(_ args: [String], done: @escaping (Bool, String) -> Void) {
        try? FileManager.default.createDirectory(atPath: root + "/data", withIntermediateDirectories: true)
        let size = { ((try? FileManager.default.attributesOfItem(atPath: self.logPath))?[.size] as? UInt64) ?? 0 }
        if size() > 1_000_000 { try? FileManager.default.removeItem(atPath: logPath) }
        let from = size(), log = logPath
        ranFrom = from

        var acts: posix_spawn_file_actions_t?, attr: posix_spawnattr_t?
        posix_spawn_file_actions_init(&acts)
        posix_spawnattr_init(&attr)
        defer { posix_spawn_file_actions_destroy(&acts); posix_spawnattr_destroy(&attr) }
        posix_spawn_file_actions_addopen(&acts, 0, "/dev/null", O_RDONLY, 0)
        posix_spawn_file_actions_addopen(&acts, 1, log, O_WRONLY | O_CREAT | O_APPEND, 0o600)
        posix_spawn_file_actions_adddup2(&acts, 1, 2)
        posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT))

        // Finder에서 켠 앱의 PATH에는 Homebrew가 없다. vn.sh도 붙이지만 여기서도 붙인다
        var e = ProcessInfo.processInfo.environment
        e["PATH"] = (e["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin") + ":/opt/homebrew/bin:/usr/local/bin"
        if e["LANG"] == nil { e["LANG"] = "ko_KR.UTF-8" }
        var argv: [UnsafeMutablePointer<CChar>?] = (["/bin/bash", "-c", #"cd "$0" && exec /bin/bash ./vn.sh "$@""#, root] + args).map { strdup($0) } + [nil]
        var envp: [UnsafeMutablePointer<CChar>?] = e.map { strdup("\($0)=\($1)") } + [nil]
        defer { argv.forEach { free($0) }; envp.forEach { free($0) } }
        var pid: pid_t = 0
        let err = posix_spawn(&pid, "/bin/bash", &acts, &attr, &argv, &envp)
        guard err == 0 else { done(false, String(cString: strerror(err))); return }
        let child = pid
        DispatchQueue.global().async {
            var st: Int32 = 0
            while waitpid(child, &st, 0) < 0 && errno == EINTR {}
            var text = ""
            if let f = FileHandle(forReadingAtPath: log) {
                try? f.seek(toOffset: from)
                text = String(decoding: (try? f.readToEnd()) ?? Data(), as: UTF8.self)
            }
            let last = text.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }.suffix(3).joined(separator: "\n")
            DispatchQueue.main.async { done(st == 0, String(last.suffix(400))) }
        }
    }
}
