// SpeechTranscriber가 지원하는/이미 설치된 언어 확인 (내려받기는 하지 않는다)
import Foundation
import Speech

@main
struct Check {
    static func main() async {
        let supported = await SpeechTranscriber.supportedLocales.map { $0.identifier(.bcp47) }
        let installed = await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) }
        print("available:", SpeechTranscriber.isAvailable)
        print("supported ko/en:", supported.filter { $0.hasPrefix("ko") || $0.hasPrefix("en-US") })
        print("installed:", installed)
    }
}
