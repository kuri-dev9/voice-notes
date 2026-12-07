// Apple SpeechAnalyzer 실시간 받아쓰기 도우미 (stdin 입력판).
// stdin으로 16kHz 모노 s16le PCM을 받는 대로 분석기에 흘려 넣고, 결과가 나올 때마다 한 줄 JSON을 찍는다:
//   {"t": 시작부터 흐른 초, "final": 확정 여부, "text": 글, "start": 오디오 시작초, "end": 오디오 끝초}
// stdin이 닫히면 남은 글을 확정하고 {"done": 초}를 찍고 끝난다.
// 사용법: apple_stt_stream <locale(ko-KR|en-US)> [--finalize-silence 0.5]
//        apple_stt_stream --install <locale>   (언어 자산을 macOS에 내려받아 설치하고 끝낸다)
// 평소 실행에서는 언어 자산이 없으면 내려받지 않고 끝낸다 (시스템 전체에 설치되므로 --install로만 받는다)
// 결과 줄에는 글자 조각별 신뢰도의 평균 "conf"(0~1)와 조각 목록 "words"([글, 시작, 끝, 신뢰도])도 넣는다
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
        if args.count > 2 && args[1] == "--install" {
            let loc = Locale(identifier: args[2])
            let t = SpeechTranscriber(locale: loc, preset: .progressiveTranscription)
            if let req = try await AssetInventory.assetInstallationRequest(supporting: [t]) {
                try await req.downloadAndInstall()
                emit(["installed": loc.identifier(.bcp47)])
            } else {
                emit(["installed": loc.identifier(.bcp47), "already": true])
            }
            return
        }
        let locale = Locale(identifier: args.count > 1 ? args[1] : "ko-KR")
        // --finalize-silence <초>: 말이 이만큼 끊기면 그 앞까지 바로 확정시킨다 (0이면 끔, Apple이 정한 때에만 확정)
        var silenceSec = 0.0
        if let i = args.firstIndex(of: "--finalize-silence"), i + 1 < args.count { silenceSec = Double(args[i + 1]) ?? 0 }
        let installed = await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) }
        guard installed.contains(locale.identifier(.bcp47)) else {
            emit(["error": "locale not installed: \(locale.identifier(.bcp47))", "installed": installed])
            return
        }
        let transcriber = SpeechTranscriber(locale: locale, transcriptionOptions: [],
                                            reportingOptions: [.volatileResults, .fastResults], attributeOptions: [.audioTimeRange, .transcriptionConfidence])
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
                // 조각별 신뢰도를 글자 수로 가중 평균
                var cs = 0.0, cn = 0
                var words: [[Any]] = []  // [글, 시작초, 끝초, 신뢰도] 조각별 (한·영 동시 실행 때 단어 단위로 고르는 데 쓴다)
                for run in r.text.runs {
                    let piece = String(r.text[run.range].characters)
                    if let c = run.transcriptionConfidence {
                        let n = piece.count
                        cs += c * Double(n); cn += n
                    }
                    if let tr = run.audioTimeRange {
                        words.append([piece, tr.start.seconds, (tr.start + tr.duration).seconds, run.transcriptionConfidence ?? -1])
                    }
                }
                var obj: [String: Any] = ["t": Date().timeIntervalSince(t0), "final": r.isFinal,
                                          "text": String(r.text.characters), "start": rs, "end": re]
                if cn > 0 { obj["conf"] = cs / Double(cn) }
                obj["words"] = words
                emit(obj)
            }
        }
        try await analyzer.start(inputSequence: stream)

        // stdin을 100ms(3200바이트)씩 읽는 대로 바꿔서 넣는다
        let stdin = FileHandle.standardInput
        var pending = Data()
        // 말 끊김 감지: 100ms 조각마다 dBFS를 재고, 최근 5초 하위 10% 값(잡음 바닥)보다 10dB 넘게 크면 말로 본다
        var fedSec = 0.0, lastSpeechEnd = 0.0, inSpeech = false, finalizedAt = 0.0
        var recentDb: [Double] = []
        var acc: [Int16] = []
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
            if silenceSec > 0 {
                pending.withUnsafeBytes { raw in
                    acc.append(contentsOf: raw.bindMemory(to: Int16.self).prefix(usable / 2))
                }
                while acc.count >= 1600 {
                    let chunk = acc.prefix(1600)
                    let ms = chunk.reduce(0.0) { $0 + Double($1) * Double($1) } / 1600.0
                    let db = 10 * log10(ms / (32768.0 * 32768.0) + 1e-12)
                    acc.removeFirst(1600)
                    recentDb.append(db)
                    if recentDb.count > 50 { recentDb.removeFirst() }
                    let floor = recentDb.sorted()[recentDb.count / 10]
                    fedSec += 0.1
                    if db > floor + 10 && db > -55 {
                        inSpeech = true; lastSpeechEnd = fedSec
                    } else if inSpeech && fedSec - lastSpeechEnd >= silenceSec && lastSpeechEnd > finalizedAt {
                        inSpeech = false
                        finalizedAt = lastSpeechEnd
                        let through = CMTime(seconds: lastSpeechEnd, preferredTimescale: 1000)
                        Task.detached { try? await analyzer.finalize(through: through) }
                    }
                }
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
