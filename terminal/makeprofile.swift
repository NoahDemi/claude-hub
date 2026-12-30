// Builds "Claude Dark.terminal", a Terminal profile file. Usage: makeprofile <out.terminal> [fontSize]
import AppKit
import CoreText

let out = CommandLine.arguments[1]
let size = CommandLine.arguments.count > 2 ? CGFloat(Double(CommandLine.arguments[2]) ?? 15) : 15

// SF Mono ships inside Terminal, not system-wide: register it so NSFont can find it.
let fontDir = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app/Contents/Resources/Fonts")
for f in (try? FileManager.default.contentsOfDirectory(at: fontDir, includingPropertiesForKeys: nil)) ?? [] {
    CTFontManagerRegisterFontsForURL(f as CFURL, .process, nil)
}
let font = NSFont(name: "SFMono-Regular", size: size) ?? NSFont(name: "Menlo-Regular", size: size)!

func arch(_ o: Any) -> Data { try! NSKeyedArchiver.archivedData(withRootObject: o, requiringSecureCoding: false) }
func col(_ hex: UInt32, _ a: CGFloat = 1) -> Data {
    arch(NSColor(srgbRed: CGFloat((hex >> 16) & 0xff) / 255, green: CGFloat((hex >> 8) & 0xff) / 255,
                 blue: CGFloat(hex & 0xff) / 255, alpha: a))
}

let p: [String: Any] = [
    "name": "Claude Dark", "type": "Window Settings", "ProfileCurrentVersion": 2.09,
    "Font": arch(font), "FontAntialias": true, "FontWidthSpacing": 1.0, "FontHeightSpacing": 1.08,
    "columnCount": 120, "rowCount": 36,
    // Body text is slightly soft and bold is gold, so bold titles and main points stand out.
    "BackgroundColor": col(0x262624), "TextColor": col(0xDAD7CD), "TextBoldColor": col(0xFFD79A),
    "CursorColor": col(0xD97757), "SelectionColor": col(0x4A4640),
    "ANSIBlackColor": col(0x3A3936), "ANSIRedColor": col(0xE5786D), "ANSIGreenColor": col(0x8FC98B),
    "ANSIYellowColor": col(0xE5C07B), "ANSIBlueColor": col(0x7FB2F0), "ANSIMagentaColor": col(0xC49BE8),
    "ANSICyanColor": col(0x6FC7C1), "ANSIWhiteColor": col(0xD6D3C8),
    "ANSIBrightBlackColor": col(0x8A877D), "ANSIBrightRedColor": col(0xF29B91), "ANSIBrightGreenColor": col(0xAEDDA9),
    "ANSIBrightYellowColor": col(0xF2D79B), "ANSIBrightBlueColor": col(0xA5CBF7), "ANSIBrightMagentaColor": col(0xD9BDF2),
    "ANSIBrightCyanColor": col(0x9ADCD7), "ANSIBrightWhiteColor": col(0xFFFFFF),
    "UseBrightBold": false, "UseBoldFonts": true, "BlinkText": false,
    "CursorType": 2, "CursorBlink": false,
    // Title bar: only the name the shell sets (see friendly.zsh).
    "ShowWindowSettingsNameInTitle": false, "ShowActiveProcessInTitle": false,
    "ShowActiveProcessArgumentsInTitle": false, "ShowShellCommandInTitle": false,
    "ShowTTYNameInTitle": false, "ShowDimensionsInTitle": false, "ShowCommandKeyInTitle": false,
    "ShowRepresentedURLInTitle": false, "ShowRepresentedURLPathInTitle": false,
    "ShowRepresentedURLInTabTitle": false, "ShowActiveProcessInTabTitle": false,
    "ShowComponentsWhenTabHasCustomTitle": false, "WindowTitle": "Terminal",
    "Bell": false, "VisualBell": false, "shellExitAction": 1, "useOptionAsMetaKey": true,
]
let data = try! PropertyListSerialization.data(fromPropertyList: p, format: .xml, options: 0)
try! data.write(to: URL(fileURLWithPath: out))
print("wrote \(out) with \(font.fontName) \(size)")
