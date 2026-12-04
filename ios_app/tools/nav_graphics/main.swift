// Renders the glasses' turn cards (Jarvis/NavGraphics.swift) to PNGs on the Mac, from real
// Apple Maps instructions, for a look before a drive.
//
//   cd ios_app
//   swiftc -O tools/nav_graphics/main.swift Jarvis/NavGraphics.swift -o /tmp/nav_graphics
//   /tmp/nav_graphics <out-folder>
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let out = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ".")
try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)

let samples: [(String, String, Double, Maneuver?, [Lane])] = [
    ("Take exit 181B onto Parham Rd North", "0.6 mi", 0.35, nil,
     [Lane(directions: [.straight], recommended: false), Lane(directions: [.straight], recommended: false),
      Lane(directions: [.straight, .slight(left: false)], recommended: true), Lane(directions: [.slight(left: false)], recommended: true)]),
    ("Take exit 79 to merge onto I-64 W toward Charlottesville, I-195 South", "1.2 mi", 0.1, nil, []),
    ("Take exit 78 onto SR-161, Arthur Ashe Boulevard", "900 ft", 0.8, .turn(left: true), []),
    ("Keep right to merge onto I-64 East toward Richmond", "400 ft", 0.7, nil, []),
    ("Turn right to merge onto I-64 West", "350 ft", 0.75, nil, []),
    ("Turn left onto W Brookland Park Blvd", "400 ft", 0.7, nil, []),
    ("Take a slight left turn onto Westwood Ave", "450 ft", 0.6, .turn(left: true), []),
    ("Take a sharp right turn onto Brookland Pkwy", "350 ft", 0.7, nil, []),
    ("Make a U-turn", "200 ft", 0.8, nil, []),
    ("At the roundabout, take the 2nd exit onto Main St", "500 ft", 0.5, nil, []),
    ("Turn right into the parking lot", "500 ft", 0.66, nil, []),
    ("The destination is on your left", "350 ft", 0.85, nil, []),
]
for (i, sample) in samples.enumerated() {
    var scene = NavScene.parse(sample.0)
    scene.distance = sample.1
    scene.progress = sample.2
    scene.then = sample.3
    scene.lanes = sample.4
    scene.eta = "Arrive 9:14 AM"
    print(String(format: "%02d", i), sample.0, "→", scene.maneuver, scene.exitNumber ?? "-", scene.shields.map { "\($0.kind) \($0.number) \($0.direction ?? "")" }, "road:", scene.road, "toward:", scene.toward ?? "-")
    guard let image = NavGraphics.render(scene) else { print("render failed"); continue }
    let url = out.appendingPathComponent(String(format: "%02d.png", i))
    let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil)!
    CGImageDestinationAddImage(dest, image, nil)
    CGImageDestinationFinalize(dest)
}

// All of them on one sheet (3 across), with a grey gutter so the black cards' edges show.
let images = (0..<samples.count).compactMap { i -> CGImage? in
    let url = out.appendingPathComponent(String(format: "%02d.png", i)) as CFURL
    guard let src = CGImageSourceCreateWithURL(url, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(src, 0, nil)
}
let cols = 3, gap = 16, cw = Int(NavGraphics.size.width), ch = Int(NavGraphics.size.height)
let rows = (images.count + cols - 1) / cols
let sheetW = cols * cw + (cols + 1) * gap, sheetH = rows * ch + (rows + 1) * gap
if let ctx = CGContext(data: nil, width: sheetW, height: sheetH, bitsPerComponent: 8, bytesPerRow: 0,
                       space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) {
    ctx.setFillColor(CGColor(red: 0.35, green: 0.35, blue: 0.38, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: sheetW, height: sheetH))
    for (i, image) in images.enumerated() {
        let c = i % cols, r = i / cols
        ctx.draw(image, in: CGRect(x: gap + c * (cw + gap), y: sheetH - (r + 1) * (ch + gap), width: cw, height: ch))
    }
    if let sheet = ctx.makeImage() {
        let dest = CGImageDestinationCreateWithURL(out.appendingPathComponent("sheet.png") as CFURL, UTType.png.identifier as CFString, 1, nil)!
        CGImageDestinationAddImage(dest, sheet, nil)
        CGImageDestinationFinalize(dest)
    }
}
