// Apple SpeechAnalyzer 실시간 받아쓰기 도우미 (stdin 입력판).
// stdin으로 16kHz 모노 s16le PCM을 받는 대로 분석기에 흘려 넣고, 결과가 나올 때마다 한 줄 JSON을 찍는다:
//   {"t": 시작부터 흐른 초, "final": 확정 여부, "text": 글, "start": 오디오 시작초, "end": 오디오 끝초}
// stdin이 닫히면 남은 글을 확정하고 {"done": 초}를 찍고 끝난다.
// 사용법: apple_stt_stream <locale(ko-KR|en-US)>
// 언어 자산이 설치돼 있지 않으면 내려받지 않고 끝낸다 (시스템 전체에 설치되므로 먼저 물어본다)
import AVFoundation
import Foundation
import Speech

func emit(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: data, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

@main
struct AppleSTTStream {
    static func main() async throws {
        let args = CommandLine.arguments
        let locale = Locale(identifier: args.count > 1 ? args[1] : "ko-KR")
        let installed = await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) }
        guard installed.contains(locale.identifier(.bcp47)) else {
            emit(["error": "locale not installed: \(locale.identifier(.bcp47))", "installed": installed])
            return
        }
        let transcriber = SpeechTranscriber(locale: locale, transcriptionOptions: [],
                                            reportingOptions: [.volatileResults, .fastResults], attributeOptions: [.audioTimeRange])
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
            emit(["error": "no audio format"])
            return
        }
        let inFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
        let conv = AVAudioConverter(from: inFormat, to: format)!
        let ratio = format.sampleRate / inFormat.sampleRate

        let (stream, builder) = AsyncStream<AnalyzerInput>.makeStream()
        let t0 = Date()
        // main은 메인 액터에서 돌고 아래 stdin 읽기가 막혀 있으므로, 결과 출력은 따로 떼어 돌린다
        let printer = Task.detached {
            for try await r in transcriber.results {
                let rs = r.range.start.seconds, re = (r.range.start + r.range.duration).seconds
                emit(["t": Date().timeIntervalSince(t0), "final": r.isFinal,
                      "text": String(r.text.characters), "start": rs, "end": re])
            }
        }
        try await analyzer.start(inputSequence: stream)

        // stdin을 100ms(3200바이트)씩 읽는 대로 바꿔서 넣는다
        let stdin = FileHandle.standardInput
        var pending = Data()
        while true {
            let got = stdin.availableData
            if got.isEmpty { break }
            pending.append(got)
            let usable = pending.count - pending.count % 2
            if usable == 0 { continue }
            let frames = AVAudioFrameCount(usable / 2)
            let src = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: frames)!
            src.frameLength = frames
            _ = pending.withUnsafeBytes { raw in
                memcpy(src.int16ChannelData![0], raw.baseAddress!, usable)
            }
            pending.removeFirst(usable)
            let dst = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(Double(frames) * ratio) + 64)!
            var fed = false
            var err: NSError?
            conv.convert(to: dst, error: &err) { _, status in
                if fed { status.pointee = .noDataNow; return nil }
                fed = true
                status.pointee = .haveData
                return src
            }
            if dst.frameLength > 0 { builder.yield(AnalyzerInput(buffer: dst)) }
        }
        builder.finish()
        try await analyzer.finalizeAndFinishThroughEndOfInput()
        _ = try? await printer.value
        emit(["done": Date().timeIntervalSince(t0)])
    }
}
