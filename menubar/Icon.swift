// 아이콘은 하나다: public/icon.svg. 앱 아이콘과 휴대폰용 PNG는 그 파일을 그대로 그리고, 메뉴 막대는 같은 좌표의 말풍선을 한 가지 색으로 그린다.
import AppKit

/// 메뉴 막대 아이콘의 상태. 오른쪽 아래의 작은 표시 모양으로 나누고, 녹음 중(파랑)과 번역 중(초록)만 바탕색을 깐다
enum Mark: CaseIterable { case off, ready, moving, recording, translating, processing, error }

/// icon.svg의 말풍선. 좌표는 원본 그대로(위가 0)
private func bubble() -> CGPath {
    let p = CGMutablePath()
    func to(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y) }
    p.move(to: to(362, 268))
    p.addLine(to: to(662, 268))
    p.addArc(tangent1End: to(792, 268), tangent2End: to(792, 398), radius: 130)
    p.addLine(to: to(792, 538))
    p.addArc(tangent1End: to(792, 668), tangent2End: to(662, 668), radius: 130)
    p.addLine(to: to(500, 668))
    p.addLine(to: to(384, 772))
    p.addCurve(to: to(350, 756), control1: to(370, 784), control2: to(350, 775))
    p.addLine(to: to(350, 667))
    p.addArc(tangent1End: to(232, 660), tangent2End: to(232, 538), radius: 124)  // 원본의 원호를 이은 것 (차이는 18pt에서 0.1pt 아래)
    p.addLine(to: to(232, 398))
    p.addArc(tangent1End: to(232, 268), tangent2End: to(362, 268), radius: 130)
    p.closeSubpath()
    return p
}

/// 채운 말풍선. 소리 막대 세 개는 뚫는다
private func fullBubble(_ c: CGContext) {
    c.addPath(bubble()); c.fillPath()
    c.setBlendMode(.clear)
    for (x, y, h) in [(352, 408, 120), (478, 348, 240), (604, 388, 160)] as [(CGFloat, CGFloat, CGFloat)] {
        c.addPath(CGPath(roundedRect: CGRect(x: x, y: y, width: 68, height: h), cornerWidth: 34, cornerHeight: 34, transform: nil))
    }
    c.fillPath()
}

/// 녹음 중·번역 중: 웹 화면과 같은 색(public/index.html의 #0066cc, #0b7552) 바탕에 흰 말풍선과 빨간 점.
/// 크기는 다른 상태와 같아 옆 아이콘이 밀리지 않는다. 색을 그대로 보이려고 template으로 두지 않는다
private func liveImage(_ mark: Mark, _ says: String?) -> NSImage {
    let img = NSImage(size: NSSize(width: 21, height: 18), flipped: true) { _ in
        guard let c = NSGraphicsContext.current?.cgContext else { return false }
        let back = mark == .recording ? CGColor(srgbRed: 0, green: 0.4, blue: 0.8, alpha: 1) : CGColor(srgbRed: 11 / 255, green: 117 / 255, blue: 82 / 255, alpha: 1)
        let white = CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1)
        c.setFillColor(back)
        c.addPath(CGPath(roundedRect: CGRect(x: 0, y: 0, width: 21, height: 18), cornerWidth: 5, cornerHeight: 5, transform: nil)); c.fillPath()
        c.beginTransparencyLayer(auxiliaryInfo: nil)
        c.setFillColor(white)
        let k: CGFloat = 0.0255
        c.saveGState()
        c.translateBy(x: 2.6 - 232 * k, y: 2.2 - 268 * k)
        c.scaleBy(x: k, y: k)
        fullBubble(c)
        c.restoreGState()
        c.endTransparencyLayer()
        // 빨간 점: 흰 테두리, 그 바깥은 바탕색으로 조금 띄워 흰 말풍선과 나눈다
        for (r, color) in [(5, back), (4.2, white), (3, CGColor(srgbRed: 0.9, green: 0.1, blue: 0.13, alpha: 1))] as [(CGFloat, CGColor)] {
            c.setFillColor(color)
            c.fillEllipse(in: CGRect(x: 16 - r, y: 13 - r, width: 2 * r, height: 2 * r))
        }
        return true
    }
    img.isTemplate = false
    img.accessibilityDescription = says
    return img
}

/// 메뉴 막대용 template 이미지 (21×18pt). 밝고 어두운 화면에 맞는 색은 macOS가 칠한다
func markImage(_ mark: Mark, _ says: String?) -> NSImage {
    if mark == .recording || mark == .translating { return liveImage(mark, says) }
    let img = NSImage(size: NSSize(width: 21, height: 18), flipped: true) { _ in
        guard let c = NSGraphicsContext.current?.cgContext else { return false }
        c.beginTransparencyLayer(auxiliaryInfo: nil)  // 뚫는 곳이 뒤 바탕까지 지우지 않게
        c.setFillColor(.black)
        c.setStrokeColor(.black)
        let k: CGFloat = 0.03
        c.saveGState()
        c.translateBy(x: 1 - 232 * k, y: 1.2 - 268 * k)
        c.scaleBy(x: k, y: k)
        if mark == .off {
            // 선이 말풍선 안쪽에만 그려지게 잘라 낸다: 바깥 크기가 채운 것과 같다
            c.addPath(bubble()); c.clip()
            c.addPath(bubble()); c.setLineWidth(2 * 1.4 / k); c.strokePath()
        } else {
            fullBubble(c)
        }
        c.restoreGState()
        badge(mark, c)
        c.endTransparencyLayer()
        return true
    }
    img.isTemplate = true
    img.accessibilityDescription = says
    return img
}

/// 오른쪽 아래 표시: 모래시계(켜고 끄는 중), 점 세 개(처리 중), 느낌표 세모(오류). 둘레는 조금 비워 말풍선과 떼어 놓는다
private func badge(_ mark: Mark, _ c: CGContext) {
    let p = CGMutablePath()
    func line(_ xy: [(CGFloat, CGFloat)]) { p.addLines(between: xy.map { CGPoint(x: $0.0, y: $0.1) }); p.closeSubpath() }
    switch mark {
    case .off, .ready, .recording, .translating: return
    case .moving: line([(14.2, 10.6), (20.2, 10.6), (17.8, 14), (20.2, 17.4), (14.2, 17.4), (16.6, 14)])
    case .processing: for x in [10.6, 14.2, 17.8] as [CGFloat] { p.addEllipse(in: CGRect(x: x, y: 13.8, width: 2.6, height: 2.6)) }
    case .error: line([(16.4, 9.2), (20.7, 17.3), (12.1, 17.3)])
    }
    c.setLineJoin(.round)
    c.setBlendMode(.clear)
    c.addPath(p); c.setLineWidth(2.4); c.drawPath(using: .fillStroke)
    c.setBlendMode(.normal)
    c.addPath(p); c.fillPath()
    if mark == .error {
        c.setBlendMode(.clear)
        c.fill([CGRect(x: 15.75, y: 12, width: 1.3, height: 2.6), CGRect(x: 15.75, y: 15.2, width: 1.3, height: 1.2)])
        c.setBlendMode(.normal)
    }
}

// ---------- 그림 파일 (./vn.sh app이 부른다) ----------
private func png(_ svg: NSImage, _ px: Int, _ path: String) -> Bool {
    guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                     isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return false }
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    svg.draw(in: NSRect(x: 0, y: 0, width: px, height: px))
    NSGraphicsContext.restoreGraphicsState()
    return (try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))) != nil
}

/// 앱 아이콘(iconset)
func writeIcon(_ svg: String, to dir: String) -> Bool {
    guard let img = NSImage(contentsOfFile: svg) else { return false }
    try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
    return [16, 32, 128, 256, 512].allSatisfy { n in
        png(img, n, "\(dir)/icon_\(n)x\(n).png") && png(img, n * 2, "\(dir)/icon_\(n)x\(n)@2x.png")
    }
}

/// 휴대폰 홈 화면용 180px. 모서리는 기기가 깎으므로 원본의 파란 네모만 남게 잘라 바탕을 꽉 채운다
func writeTouchIcon(_ svg: String, to path: String) -> Bool {
    guard let s = try? String(contentsOfFile: svg, encoding: .utf8) else { return false }
    let full = s.replacingOccurrences(of: "viewBox=\"0 0 1024 1024\"", with: "viewBox=\"100 100 824 824\"").replacingOccurrences(of: "rx=\"186\"", with: "rx=\"0\"")
    guard full.contains("100 100 824 824"), full.contains("rx=\"0\""), let img = NSImage(data: Data(full.utf8)) else { return false }
    return png(img, 180, path)
}
