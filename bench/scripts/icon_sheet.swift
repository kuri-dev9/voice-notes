// 메뉴 막대 상태 아이콘과 앱·휴대폰 아이콘을 밝고 어두운 바탕에 한 장으로 모아 그린다.
// 사용법: d=$(mktemp -d); cp bench/scripts/icon_sheet.swift $d/main.swift; swiftc menubar/Icon.swift $d/main.swift -o $d/sheet && $d/sheet <저장할 PNG>
import AppKit

let names: [(Mark, String)] = [(.off, "꺼짐"), (.ready, "준비됨"), (.moving, "켜고 끄는 중"), (.recording, "녹음 중"), (.translating, "번역 중"), (.processing, "처리 중"), (.error, "오류")]
func tinted(_ m: Mark, _ color: NSColor, _ scale: CGFloat) -> NSImage {  // macOS가 template을 칠하는 것처럼. scale: 18pt를 몇 배 화소로 그리나
    let src = markImage(m, nil), w = Int(21 * scale), h = Int(18 * scale)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let r = NSRect(x: 0, y: 0, width: w, height: h)
    src.draw(in: r)
    if src.isTemplate { color.set(); r.fill(using: .sourceIn) }
    NSGraphicsContext.restoreGraphicsState()
    let out = NSImage(size: r.size)
    out.addRepresentation(rep)
    return out
}
let W = 1536, H = 1040
let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: W, pixelsHigh: H, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
let cg = NSGraphicsContext.current!
func say(_ s: String, _ x: CGFloat, _ y: CGFloat, _ c: NSColor) { (s as NSString).draw(at: NSPoint(x: x, y: y), withAttributes: [.font: NSFont.systemFont(ofSize: 17), .foregroundColor: c]) }
for (row, (bg, fg)) in [(NSColor(white: 0.95, alpha: 1), NSColor(white: 0.1, alpha: 1)), (NSColor(white: 0.13, alpha: 1), NSColor.white)].enumerated() {
    let y = CGFloat(H - 400 * (row + 1))
    bg.setFill()
    NSRect(x: 0, y: y, width: CGFloat(W), height: 400).fill()
    for (i, (m, name)) in names.enumerated() {
        let x = CGFloat(20 + i * 216)
        say(name, x, y + 366, fg)
        cg.imageInterpolation = .high
        tinted(m, fg, 9).draw(in: NSRect(x: x, y: y + 190, width: 189, height: 162))
        cg.imageInterpolation = .none
        tinted(m, fg, 1).draw(in: NSRect(x: x, y: y + 140, width: 21, height: 18))       // 1배 화면의 실제 화소
        tinted(m, fg, 2).draw(in: NSRect(x: x + 50, y: y + 131, width: 42, height: 36))  // Retina의 실제 화소
        tinted(m, fg, 2).draw(in: NSRect(x: x, y: y + 12, width: 126, height: 108))      // Retina 화소를 3배로
    }
}
NSColor.white.setFill()
NSRect(x: 0, y: 0, width: W, height: 240).fill()
cg.imageInterpolation = .high
var x: CGFloat = 20
let svg = NSImage(contentsOfFile: "public/icon.svg")!
for n in [200, 128, 64, 32, 16] as [CGFloat] { svg.draw(in: NSRect(x: x, y: 20, width: n, height: n)); x += n + 30 }
NSImage(contentsOfFile: "public/apple-touch-icon.png")!.draw(in: NSRect(x: x + 40, y: 20, width: 180, height: 180))
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
