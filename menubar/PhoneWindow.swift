// 휴대폰 QR 창: 지금 외부 주소를 큰 QR로 보여 주고, 주소가 바뀌면 바로 새로 그린다.
import AppKit
import CoreImage

func qrImage(_ text: String) -> NSImage? {
    guard let f = CIFilter(name: "CIQRCodeGenerator") else { return nil }
    f.setValue(Data(text.utf8), forKey: "inputMessage")
    f.setValue("M", forKey: "inputCorrectionLevel")
    guard let out = f.outputImage?.transformed(by: CGAffineTransform(scaleX: 12, y: 12)) else { return nil }
    let rep = NSCIImageRep(ciImage: out), img = NSImage(size: rep.size)
    img.addRepresentation(rep)
    return img
}

/// 앱 아이콘(iconset)을 그린다
func writeIcon(to dir: String) {
    try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
    for (name, px) in [("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64), ("128x128", 128), ("128x128@2x", 256), ("256x256", 256), ("256x256@2x", 512), ("512x512", 512), ("512x512@2x", 1024)] {
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                         isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { continue }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        let s = CGFloat(px), box = NSRect(x: s * 0.1, y: s * 0.1, width: s * 0.8, height: s * 0.8)
        NSColor(red: 0.15, green: 0.39, blue: 0.92, alpha: 1).setFill()
        NSBezierPath(roundedRect: box, xRadius: s * 0.18, yRadius: s * 0.18).fill()
        let conf = NSImage.SymbolConfiguration(pointSize: s * 0.42, weight: .medium).applying(.init(paletteColors: [.white]))
        if let mark = NSImage(systemSymbolName: "captions.bubble", accessibilityDescription: nil)?.withSymbolConfiguration(conf) {
            mark.draw(in: NSRect(x: (s - mark.size.width) / 2, y: (s - mark.size.height) / 2, width: mark.size.width, height: mark.size.height))
        }
        NSGraphicsContext.restoreGraphicsState()
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "\(dir)/icon_\(name).png"))
    }
}

final class PhoneWindow: NSObject, NSWindowDelegate {
    unowned let app: App
    var changed = false  // 켜 둔 동안 주소가 바뀌었다 (창을 닫을 때까지 알린다)
    private var window: NSWindow?
    private let title = NSTextField(labelWithString: ""), notice = NSTextField(wrappingLabelWithString: "")
    private let address = NSTextField(wrappingLabelWithString: ""), note = NSTextField(wrappingLabelWithString: "")
    private let qr = NSImageView(), button = NSButton(title: "", target: nil, action: nil)
    private var shown = "-"
    private var copied = false

    init(app: App) { self.app = app }
    var isVisible: Bool { window?.isVisible ?? false }

    func show() {
        if window == nil { build() }
        shown = "-"
        draw()
        window?.center()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func close() { window?.close() }

    private func build() {
        title.font = .boldSystemFont(ofSize: 17)
        notice.font = .boldSystemFont(ofSize: 13)
        notice.textColor = .systemRed
        address.isSelectable = true
        address.font = .systemFont(ofSize: 13)
        note.textColor = .secondaryLabelColor
        note.font = .systemFont(ofSize: 12)
        for t in [title, notice, address, note] { t.alignment = .center }
        for t in [notice, address, note] { t.preferredMaxLayoutWidth = 320 }
        // 어두운 화면에서도 찍히게 QR 둘레는 늘 흰색
        qr.wantsLayer = true
        qr.layer?.backgroundColor = NSColor.white.cgColor
        qr.layer?.cornerRadius = 10
        qr.imageScaling = .scaleProportionallyUpOrDown
        qr.setAccessibilityLabel("휴대폰으로 찍을 외부 주소 QR")
        button.target = self
        button.action = #selector(press)
        button.bezelStyle = .rounded
        button.controlSize = .large
        let st = NSStackView(views: [title, notice, qr, address, button, note])
        st.orientation = .vertical
        st.spacing = 12
        st.edgeInsets = NSEdgeInsets(top: 20, left: 24, bottom: 20, right: 24)
        st.translatesAutoresizingMaskIntoConstraints = false
        let w = NSWindow(contentRect: .init(x: 0, y: 0, width: 368, height: 300), styleMask: [.titled, .closable], backing: .buffered, defer: true)
        w.title = "휴대폰에서 접속"
        w.isReleasedWhenClosed = false
        w.delegate = self
        let v = NSView()
        v.addSubview(st)
        w.contentView = v
        NSLayoutConstraint.activate([st.topAnchor.constraint(equalTo: v.topAnchor), st.bottomAnchor.constraint(equalTo: v.bottomAnchor),
                                     st.leadingAnchor.constraint(equalTo: v.leadingAnchor), st.trailingAnchor.constraint(equalTo: v.trailingAnchor),
                                     v.widthAnchor.constraint(equalToConstant: 368),
                                     qr.widthAnchor.constraint(equalToConstant: 300), qr.heightAnchor.constraint(equalToConstant: 300)])
        window = w
    }

    func draw() {
        guard window != nil else { return }
        let tunnel = app.server.tunnel, url = app.server.readyURL, on = app.server.tunnelOn, pw = app.server.hasPassword
        let key = "\(url ?? "")|\(tunnel?.open == true)|\(url == nil ? tunnel?.sec ?? 0 : 0)|\(on)|\(pw)|\(app.up)|\(app.moving ?? "")|\(app.want != nil)|\(app.state)|\(changed)|\(copied)"
        if key == shown { return }
        shown = key
        let slow = url != nil && tunnel?.open == false
        notice.stringValue = slow ? "아직 안 열릴 수 있어요. 안 열리면 1~2분 뒤에 다시 찍어 주세요." : "주소가 바뀌었어요. QR을 다시 찍어 주세요."
        notice.isHidden = !(slow || changed && url != nil)
        qr.isHidden = url == nil
        address.isHidden = url == nil
        button.isEnabled = app.moving == nil
        button.isHidden = false
        if let url {
            title.stringValue = "휴대폰 카메라로 찍어 주세요"
            qr.image = qrImage(url)
            address.stringValue = url
            button.title = copied ? "복사했어요" : "주소 복사"
            note.stringValue = "비밀번호를 넣어야 열려요. 녹음하려면 Chrome이나 Safari로 열어 주세요.\n\n녹음하는 동안 휴대폰 화면을 켜 두고, 맥 덮개는 닫지 마세요."
        } else if let tunnel {
            title.stringValue = "주소를 준비하고 있어요 (\(tunnel.sec)초)"
            button.isHidden = true
            note.stringValue = "보통 1~2분 안에 열려요. 열리는 것을 확인하면 여기에 QR이 나와요."
        } else if on || app.moving != nil || app.want != nil {
            title.stringValue = app.moving == nil && on ? "새 주소를 받는 중이에요" : app.state.text
            button.isHidden = true
            note.stringValue = "준비되면 여기에 QR이 나와요."
        } else if !app.up {
            title.stringValue = "voice-notes가 꺼져 있어요"
            button.isHidden = true
            note.stringValue = "메뉴에서 [휴대폰에서 접속]을 눌러 주세요."
        } else {
            title.stringValue = pw ? "외부 주소가 꺼져 있어요" : "먼저 비밀번호를 정해 주세요"
            button.title = pw ? "외부 주소 켜기" : "비밀번호 정하러 가기"
            note.stringValue = pw ? "켜면 비밀번호를 아는 사람만 어디서든 열 수 있어요. 켤 때마다 주소가 바뀌어요." : "비밀번호가 없으면 외부 주소를 켤 수 없어요."
        }
        // 내용에 맞게 창 높이를 바꾼다 (위쪽 자리는 그대로)
        if let w = window, let v = w.contentView {
            v.layoutSubtreeIfNeeded()
            let top = w.frame.maxY, f = w.frameRect(forContentRect: NSRect(origin: .zero, size: v.fittingSize))
            w.setFrame(NSRect(x: w.frame.minX, y: top - f.height, width: f.width, height: f.height), display: true)
        }
    }

    @objc private func press() {
        if let url = app.server.tunnelURL {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(url, forType: .string)
            copied = true
            draw()
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self.copied = false; self.draw() }
        } else if app.server.hasPassword { app.openTunnel() } else { app.openPassword() }
    }

    func windowWillClose(_ n: Notification) { changed = false }
}
