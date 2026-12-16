// Apple 번역(Translation 프레임워크) 도우미. 워커(worker/mt.py)가 하나만 띄워 두고 초벌 번역을 시킨다.
// macOS 26.4 이상. 이 Mac에서 기기 안에서만 번역하고, 언어 파일이 없으면 내려받지 않고 오류를 준다.
//
// stdin, stdout 모두 한 줄에 JSON 하나:
//   {"id": 번호, "src": "ja", "dst": "ko", "text": 글}  →  {"id": 번호, "text": 번역} 또는 {"id": 번호, "error": 까닭, "pair": 그 언어쌍이 아예 안 되나}
// 언어쌍마다 세션을 한 번 만들어 계속 쓴다 (세션의 첫 문장은 1초쯤, 그 뒤로는 0.2~0.5초).
// 온 차례대로 하나씩 번역한다. stdin이 닫히면(워커가 꺼지거나 죽으면) 하던 번역이 있어도 바로 끝난다.
import Foundation
import Translation

func emit(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: data, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

struct Job: Decodable, Sendable {
    let id: Int
    let src: String
    let dst: String
    let text: String
}

@main
struct AppleTranslate {
    static func main() async {
        let (jobs, inbox) = AsyncStream<Job>.makeStream()
        Thread.detachNewThread {
            while let line = readLine() {
                if let job = try? JSONDecoder().decode(Job.self, from: Data(line.utf8)) { inbox.yield(job) }
            }
            exit(0)
        }
        var sessions: [String: TranslationSession] = [:]
        for await job in jobs {
            let pair = "\(job.src)>\(job.dst)"
            let src = Locale.Language(identifier: job.src), dst = Locale.Language(identifier: job.dst)
            do {
                if sessions[pair] == nil {
                    let status = await LanguageAvailability(preferredStrategy: .highFidelity).status(from: src, to: dst)
                    guard status == .installed else {
                        emit(["id": job.id, "error": status == .supported ? "언어 파일이 없어요" : "지원하지 않는 언어예요", "pair": true])
                        continue
                    }
                    // lowLatency는 언어 파일이 있어도 notInstalled 오류가 난다
                    sessions[pair] = TranslationSession(installedSource: src, target: dst, preferredStrategy: .highFidelity)
                }
                emit(["id": job.id, "text": try await sessions[pair]!.translate(job.text).targetText])
            } catch {
                sessions[pair] = nil  // 다음에는 세션을 새로 만든다
                emit(["id": job.id, "error": "\(error)", "pair": false])
            }
        }
    }
}
