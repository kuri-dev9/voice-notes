// Apple SpeechAnalyzer(SpeechTranscriber) 실시간 받아쓰기 도우미. 워커(worker/apple_live.py)가 언어마다 하나씩 띄운다.
// macOS 26 이상, 이 Mac에서 기기 안에서만 받아쓴다 (소리가 밖으로 나가지 않는다).
//
// 사용법:
//   apple_stt_stream <locale>            실시간 받아쓰기 (예: ko-KR, en-US)
//   apple_stt_stream --locales           지원·설치된 언어를 JSON 한 줄로 찍고 끝낸다
//   apple_stt_stream --install <locale>  언어팩을 macOS에 내려받아 설치하고 끝낸다 (이때만 내려받는다)
// 실시간 받아쓰기에서 언어팩이 없으면 내려받지 않고 {"error": ...}를 찍고 끝낸다.
//
// stdin: [종류 1바이트][길이 4바이트 little-endian][내용] 묶음이 이어진다
//   'A' 내용 = 16kHz 모노 s16le PCM
//   'F' 내용 없음 = 지금까지 넣은 소리까지 바로 확정시킨다, 내용이 float64(초)면 그 시각까지 (서버가 말 끝을 알아챘을 때)
// stdin이 닫히면 남은 글을 확정하고 {"done": true}를 찍고 끝난다.
// stdout: 한 줄에 JSON 하나
//   {"final": 확정 여부, "text": 글, "start": 오디오 시작초, "end": 끝초, "conf": 신뢰도(0~1),
//    "words": [[조각, 시작초, 끝초, 신뢰도]...]}   (임시 결과에는 조각별 시간·신뢰도가 없다)
//   {"ready": true}  받을 준비가 됐다 (언어팩이 없으면 대신 {"error": ...})
//   {"finalized": 초}  'F'로 그 시각까지 확정을 마쳤다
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
        if args.count > 1 && args[1] == "--locales" {
            let supported = await SpeechTranscriber.supportedLocales.map { $0.identifier(.bcp47) }
            let installed = await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) }
            emit(["available": SpeechTranscriber.isAvailable, "supported": supported, "installed": installed])
            return
        }
        if args.count > 2 && args[1] == "--install" {
            let loc = Locale(identifier: args[2])
            let t = SpeechTranscriber(locale: loc, preset: .progressiveTranscription)
            do {
                if let req = try await AssetInventory.assetInstallationRequest(supporting: [t]) {
                    try await req.downloadAndInstall()
                }
                emit(["installed": loc.identifier(.bcp47)])
            } catch {
                emit(["error": "install failed: \(error.localizedDescription)"])
            }
            return
        }
        let locale = Locale(identifier: args.count > 1 ? args[1] : "ko-KR")
        let installed = await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) }
        guard installed.contains(locale.identifier(.bcp47)) else {
            emit(["error": "locale not installed: \(locale.identifier(.bcp47))"])
            return
        }
        // fastResults: 문장이 끝나기 전에도 임시 글자를 0.5~1초마다 낸다 (없으면 문장이 끝나야 글자가 나왔다)
        let transcriber = SpeechTranscriber(locale: locale, transcriptionOptions: [],
                                            reportingOptions: [.volatileResults, .fastResults],
                                            attributeOptions: [.audioTimeRange, .transcriptionConfidence])
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
            emit(["error": "no audio format"])
            return
        }
        let inFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
        let conv = AVAudioConverter(from: inFormat, to: format)!
        let ratio = format.sampleRate / inFormat.sampleRate

        let (stream, builder) = AsyncStream<AnalyzerInput>.makeStream()
        // main은 메인 액터에서 돌고 아래 stdin 읽기가 막혀 있으므로, 결과 출력은 따로 떼어 돌린다
        let printer = Task.detached {
            for try await r in transcriber.results {
                let rs = r.range.start.seconds, re = (r.range.start + r.range.duration).seconds
                var cs = 0.0, cn = 0
                var words: [[Any]] = []
                for run in r.text.runs {
                    let piece = String(r.text[run.range].characters)
                    if let c = run.transcriptionConfidence {
                        cs += c * Double(piece.count); cn += piece.count
                    }
                    if let tr = run.audioTimeRange {
                        words.append([piece, tr.start.seconds, (tr.start + tr.duration).seconds,
                                      run.transcriptionConfidence ?? -1])
                    }
                }
                var obj: [String: Any] = ["final": r.isFinal, "text": String(r.text.characters), "start": rs, "end": re,
                                          "words": words]
                if cn > 0 { obj["conf"] = cs / Double(cn) }
                emit(obj)
            }
        }
        try await analyzer.start(inputSequence: stream)
        emit(["ready": true])
        // 워커가 갑자기 죽어 이 프로세스가 고아가 되면(부모가 launchd로 바뀜) 스스로 끝낸다 (도우미가 남아 쌓였다)
        let parent = getppid()
        Task.detached {
            while true {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                if getppid() != parent { exit(0) }
            }
        }

        let stdin = FileHandle.standardInput
        var buf = Data()
        var fedFrames = 0  // 지금까지 넣은 16kHz 샘플 수
        func feed(_ pcm: Data) {
            let usable = pcm.count - pcm.count % 2
            if usable == 0 { return }
            let frames = AVAudioFrameCount(usable / 2)
            let src = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: frames)!
            src.frameLength = frames
            _ = pcm.withUnsafeBytes { raw in memcpy(src.int16ChannelData![0], raw.baseAddress!, usable) }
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
            fedFrames += Int(frames)
        }
        reading: while true {
            let got = stdin.availableData
            if got.isEmpty { break }
            buf.append(got)
            while buf.count >= 5 {
                let kind = buf[buf.startIndex]
                let n = buf.subdata(in: buf.startIndex + 1 ..< buf.startIndex + 5)
                    .withUnsafeBytes { Int(UInt32(littleEndian: $0.loadUnaligned(as: UInt32.self))) }
                if buf.count < 5 + n { break }
                let body = buf.subdata(in: buf.startIndex + 5 ..< buf.startIndex + 5 + n)
                buf.removeFirst(5 + n)
                switch kind {
                case UInt8(ascii: "A"):
                    feed(body)
                case UInt8(ascii: "F"):
                    // 내용이 8바이트면 그 시각(초, float64)까지만 확정한다. 말 끝을 알아챈 때에는 다음 말의 첫소리가 이미
                    // 들어와 있을 수 있어서, 넣은 데까지 다 확정하면 그 첫 단어가 잘렸다 ("아마" → "아")
                    var sec = Double(fedFrames) / 16000.0
                    if body.count == 8 {
                        let want = body.withUnsafeBytes { Double(bitPattern: UInt64(littleEndian: $0.loadUnaligned(as: UInt64.self))) }
                        sec = min(sec, want)
                    }
                    let through = CMTime(seconds: sec, preferredTimescale: 16000)
                    Task.detached {
                        try? await analyzer.finalize(through: through)
                        emit(["finalized": sec])
                    }
                default:
                    emit(["error": "bad frame"])
                    break reading
                }
            }
        }
        builder.finish()
        try await analyzer.finalizeAndFinishThroughEndOfInput()
        _ = try? await printer.value
        emit(["done": true])
    }
}
