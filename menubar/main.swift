import AppKit

let args = CommandLine.arguments
if args.count > 3 && args[1] == "--icon" { exit(writeIcon(args[2], to: args[3]) ? 0 : 1) }             // ./vn.sh app이 앱 아이콘을 만들 때
if args.count > 3 && args[1] == "--touch-icon" { exit(writeTouchIcon(args[2], to: args[3]) ? 0 : 1) }  // public/icon.svg를 바꿨을 때 휴대폰용 PNG
let delegate = App()
NSApplication.shared.delegate = delegate
NSApplication.shared.setActivationPolicy(.accessory)
NSApplication.shared.run()
