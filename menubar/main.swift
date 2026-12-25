import AppKit

if CommandLine.arguments.count > 2 && CommandLine.arguments[1] == "--icon" {  // ./vn.sh app이 앱 아이콘을 만들 때
    writeIcon(to: CommandLine.arguments[2])
    exit(0)
}
let delegate = App()
NSApplication.shared.delegate = delegate
NSApplication.shared.setActivationPolicy(.accessory)
NSApplication.shared.run()
