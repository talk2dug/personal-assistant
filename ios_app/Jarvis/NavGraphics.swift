import CoreGraphics
import CoreText
import Foundation

// The glasses' turn card, drawn as one picture instead of text in a box (his ask, 2026-12-04:
// "exit boards or lanes ... something that isn't just boring text in a box").
//
// CoreGraphics and CoreText only, no UIKit, so tools/nav_graphics renders the same cards to
// PNGs on the Mac for a look before a drive. The glasses' display is additive: black is
// see-through, so the background stays black and everything on it is bright.
//
// Apple's directions give a sentence per step ("Take exit 79 to merge onto I-64 W toward
// Charlottesville, I-195 South"); NavScene.parse pulls the maneuver, exit number, route shields,
// road and control city out of it. Lanes are drawn when a source provides them (Google's
// Navigation SDK does; Apple's MKRoute doesn't).

enum Maneuver: Equatable {
    case straight
    case turn(left: Bool), slight(left: Bool), sharp(left: Bool)
    case uturn(left: Bool)
    case exit(left: Bool)          // off-ramp: the highway carries on, he leaves it
    case keep(left: Bool)          // fork
    case merge(left: Bool)
    case roundabout(exit: Int?)
    case arrive(side: Bool?)       // true = left, false = right, nil = ahead

    /// The arrow's heading in degrees from straight up; negative is left.
    var angle: CGFloat {
        switch self {
        case .straight, .arrive, .roundabout, .merge: return 0
        case .turn(let l): return l ? -90 : 90
        case .slight(let l), .exit(let l), .keep(let l): return l ? -40 : 40
        case .sharp(let l): return l ? -140 : 140
        case .uturn(let l): return l ? -180 : 180
        }
    }
}

struct Shield: Equatable {
    enum Kind { case interstate, us, state }
    let kind: Kind
    let number: String
    let direction: String?     // "WEST"
}

struct Lane: Equatable {
    /// Directions this lane goes, as maneuvers (straight, slight, turn...).
    let directions: [Maneuver]
    let recommended: Bool
}

struct NavScene: Equatable {
    var maneuver: Maneuver = .straight
    var exitNumber: String?
    var shields: [Shield] = []
    var road = ""
    var toward: String?
    var distance = ""
    /// 0 when the card first shows, 1 at the turn.
    var progress: Double = 0
    var then: Maneuver?
    var eta = ""
    var lanes: [Lane] = []

    var isHighway: Bool { exitNumber != nil || !shields.isEmpty }

    // MARK: reading Apple's sentence

    static func parse(_ instruction: String) -> NavScene {
        var scene = NavScene()
        let s = instruction
        let low = s.lowercased()
        let left = low.contains("left") && !low.contains("right") ? true
            : low.contains("right") && !low.contains("left") ? false
            : low.range(of: "left")?.lowerBound ?? low.endIndex < (low.range(of: "right")?.lowerBound ?? low.endIndex)

        if low.contains("arrive") || low.contains("destination") {
            scene.maneuver = .arrive(side: low.contains("left") ? true : low.contains("right") ? false : nil)
        } else if low.contains("u-turn") || low.contains("make a u") {
            scene.maneuver = .uturn(left: !low.contains("right"))
        } else if low.contains("roundabout") || low.contains("traffic circle") {
            let ordinals = ["first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5]
            scene.maneuver = .roundabout(exit: ordinals.first { low.contains("\($0.key) exit") }?.value)
        } else if low.contains("exit") || low.contains("ramp") {
            scene.maneuver = .exit(left: low.contains("left"))
        } else if low.contains("keep") || low.contains("fork") || low.contains("bear") {
            scene.maneuver = .keep(left: left)
        } else if low.contains("merge") && !low.contains("turn") {
            scene.maneuver = .merge(left: low.contains("left"))
        } else if low.contains("sharp") {
            scene.maneuver = .sharp(left: left)
        } else if low.contains("slight") {
            scene.maneuver = .slight(left: left)
        } else if low.contains("left") || low.contains("right") {
            scene.maneuver = .turn(left: left)
        }

        if let m = s.range(of: #"(?i)\bexit (\d+[A-Z]?)"#, options: .regularExpression) {
            scene.exitNumber = String(s[m]).split(separator: " ").last.map(String.init)?.uppercased()
        }
        // "I-64 W", "US-1 North", "SR-161", "VA-288"
        let routePattern = #"\b(I|US|SR|VA)-(\d+[A-Z]?)(?: (N|S|E|W|North|South|East|West)\b)?"#
        let regex = try? NSRegularExpression(pattern: routePattern)
        let ns = s as NSString
        for match in regex?.matches(in: s, range: NSRange(location: 0, length: ns.length)) ?? [] {
            let kindText = ns.substring(with: match.range(at: 1))
            let kind: Shield.Kind = kindText == "I" ? .interstate : kindText == "US" ? .us : .state
            var direction: String?
            if match.range(at: 3).location != NSNotFound {
                let d = ns.substring(with: match.range(at: 3))
                direction = ["N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST"][d] ?? d.uppercased()
            }
            let shield = Shield(kind: kind, number: ns.substring(with: match.range(at: 2)), direction: direction)
            if !scene.shields.contains(shield) { scene.shields.append(shield) }
        }

        // The road: after "onto", up to "toward"; route numbers go on shields instead.
        var road = ""
        if let onto = s.range(of: " onto ") {
            road = String(s[onto.upperBound...])
        } else if let into = s.range(of: " into ") {
            road = String(s[into.upperBound...]).replacingOccurrences(of: "the ", with: "").capitalized
        } else if let on = s.range(of: " on ") {
            road = String(s[on.upperBound...])
        } else if !scene.isHighway, let to = s.range(of: " to ") {
            road = String(s[to.upperBound...])
        }
        var toward: String?
        if let t = road.range(of: " toward ") ?? s.range(of: " toward ") {
            let source = road.range(of: " toward ") != nil ? road : s
            toward = String(source[t.upperBound...])
            if road.range(of: " toward ") != nil { road = String(road[..<t.lowerBound]) }
        }
        func clean(_ text: String) -> String {
            text.replacingOccurrences(of: routePattern, with: "", options: .regularExpression)
                .replacingOccurrences(of: #"^[\s,/-]+|[\s,/-]+$"#, with: "", options: .regularExpression)
                .replacingOccurrences(of: #"\s*,\s*,\s*"#, with: ", ", options: .regularExpression)
        }
        scene.road = clean(road)
        if let toward {
            let cities = toward.split(separator: ",").map { clean(String($0)) }.filter { !$0.isEmpty }
            scene.toward = cities.isEmpty ? nil : cities.prefix(2).joined(separator: " · ")
        }
        if case .arrive = scene.maneuver { scene.road = "" }
        return scene
    }
}

// MARK: drawing

enum NavGraphics {
    static let size = CGSize(width: 600, height: 380)

    static let white = CGColor(red: 1, green: 1, blue: 1, alpha: 1)
    static let dim = CGColor(red: 1, green: 1, blue: 1, alpha: 0.32)
    static let signGreen = CGColor(red: 0.02, green: 0.45, blue: 0.24, alpha: 1)
    static let accent = CGColor(red: 0.30, green: 0.80, blue: 1.0, alpha: 1)
    static let interstateBlue = CGColor(red: 0.0, green: 0.25, blue: 0.62, alpha: 1)
    static let interstateRed = CGColor(red: 0.78, green: 0.08, blue: 0.14, alpha: 1)
    static let black = CGColor(red: 0, green: 0, blue: 0, alpha: 1)

    /// The card for one moment of a drive, as a bitmap for the glasses.
    static func render(_ scene: NavScene) -> CGImage? {
        let w = Int(size.width), h = Int(size.height)
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        // Top-left origin, like a screen.
        ctx.translateBy(x: 0, y: CGFloat(h))
        ctx.scaleBy(x: 1, y: -1)
        ctx.setFillColor(black)
        ctx.fill(CGRect(origin: .zero, size: size))

        if scene.isHighway, case .arrive = scene.maneuver {} else if scene.isHighway {
            drawHighway(scene, ctx)
            return ctx.makeImage()
        }
        drawTurn(scene, ctx)
        return ctx.makeImage()
    }

    // A green guide sign over the road, then distance and lanes.
    private static func drawHighway(_ scene: NavScene, _ ctx: CGContext) {
        let tabHeight: CGFloat = scene.exitNumber == nil ? 0 : 44
        let board = CGRect(x: 14, y: 14 + tabHeight, width: 572, height: 196)
        // The exit tab sits on the sign's top edge, on the side the exit leaves.
        let exitLeft: Bool = { if case .exit(let l) = scene.maneuver { return l }; return false }()
        if let exit = scene.exitNumber {
            let label = "EXIT \(exit)"
            let font = boldFont(30)
            let tw = textWidth(label, font) + 36
            let tab = CGRect(x: exitLeft ? board.minX + 26 : board.maxX - tw - 26, y: 14, width: tw, height: tabHeight + 12)
            roundRect(ctx, tab, 10, fill: signGreen, stroke: white, line: 3)
            drawText(label, font, white, at: CGPoint(x: tab.midX, y: tab.minY + 8), align: .center, ctx)
        }
        roundRect(ctx, board, 18, fill: signGreen, stroke: white, line: 4)
        if scene.exitNumber != nil {
            // Cover the tab's bottom border where it joins the sign.
            let font = boldFont(30)
            let tw = textWidth("EXIT \(scene.exitNumber!)", font) + 36
            ctx.setFillColor(signGreen)
            ctx.fill(CGRect(x: (exitLeft ? board.minX + 26 : board.maxX - tw - 26) + 3, y: board.minY - 3, width: tw - 6, height: 8))
        }

        // Arrow on the exit side, as on an exit-direction sign.
        let arrowBox = CGRect(x: exitLeft ? board.minX + 18 : board.maxX - 128, y: board.minY + 28, width: 110, height: 140)
        drawSignArrow(scene.maneuver, in: arrowBox, ctx)

        var textLeft = board.minX + 28
        var textRight = board.maxX - 28
        if exitLeft { textLeft = arrowBox.maxX + 8 } else { textRight = arrowBox.minX - 8 }
        var y = board.minY + 22
        if !scene.shields.isEmpty {
            var x = textLeft
            for shield in scene.shields.prefix(3) {
                let used = drawShield(shield, at: CGPoint(x: x, y: y), height: 66, ctx)
                x += used + 14
            }
            y += 76
        }
        let main = scene.road.isEmpty ? (scene.toward ?? "") : scene.road
        let sub = scene.road.isEmpty ? nil : scene.toward
        if !main.isEmpty {
            let font = fittedFont(main, maxWidth: textRight - textLeft, start: scene.shields.isEmpty ? 50 : 40, min: 24)
            drawText(main, font, white, at: CGPoint(x: textLeft, y: y), align: .left, ctx)
            y += CTFontGetSize(font) + 10
        }
        if let sub, y < board.maxY - 30 {
            let font = fittedFont(sub, maxWidth: textRight - textLeft, start: 30, min: 20)
            drawText(sub, font, white, at: CGPoint(x: textLeft, y: y), align: .left, ctx)
        }

        drawFooter(scene, top: board.maxY + 18, ctx)
    }

    // A big arrow on the left, the distance and street on the right.
    private static func drawTurn(_ scene: NavScene, _ ctx: CGContext) {
        let arrowBox = CGRect(x: 22, y: 26, width: 200, height: 220)
        drawManeuver(scene.maneuver, in: arrowBox, ctx)

        let left: CGFloat = 248, right: CGFloat = 584
        var y: CGFloat = 34
        if !scene.distance.isEmpty {
            drawText(scene.distance, boldFont(84), white, at: CGPoint(x: left, y: y), align: .left, ctx)
            y += 98
        }
        var headline = scene.road
        if case .arrive(let side) = scene.maneuver {
            headline = side == true ? "Destination on the left" : side == false ? "Destination on the right" : "Destination ahead"
        }
        if !headline.isEmpty {
            let lines = wrap(headline, maxWidth: right - left, font: boldFont(40), maxLines: 2)
            for line in lines {
                drawText(line, boldFont(40), white, at: CGPoint(x: left, y: y), align: .left, ctx)
                y += 48
            }
        }
        if let toward = scene.toward, y < 230 {
            drawText(toward, regularFont(28), dim, at: CGPoint(x: left, y: y + 4), align: .left, ctx)
        }
        drawFooter(scene, top: 262, ctx)
    }

    /// Distance (highway), the countdown bar, lanes, "then", arrival time.
    private static func drawFooter(_ scene: NavScene, top: CGFloat, _ ctx: CGContext) {
        var x: CGFloat = 22
        let bottom = size.height - 14
        if scene.isHighway, !scene.distance.isEmpty {
            drawText(scene.distance, boldFont(62), white, at: CGPoint(x: x, y: top - 4), align: .left, ctx)
            x += textWidth(scene.distance, boldFont(62)) + 26
        }
        if !scene.lanes.isEmpty {
            let laneWidth: CGFloat = 54
            for (i, lane) in scene.lanes.prefix(6).enumerated() {
                let box = CGRect(x: x + CGFloat(i) * laneWidth, y: top + 2, width: laneWidth, height: 62)
                if i > 0 {
                    ctx.setStrokeColor(dim); ctx.setLineWidth(2); ctx.setLineDash(phase: 0, lengths: [8, 6])
                    ctx.move(to: CGPoint(x: box.minX, y: box.minY)); ctx.addLine(to: CGPoint(x: box.minX, y: box.maxY)); ctx.strokePath()
                    ctx.setLineDash(phase: 0, lengths: [])
                }
                for d in lane.directions {
                    drawManeuver(d, in: box.insetBy(dx: 10, dy: 6), ctx, color: lane.recommended ? white : dim, thin: true)
                }
            }
            x += CGFloat(min(scene.lanes.count, 6)) * laneWidth + 22
        }
        // The countdown: fills as the turn comes up.
        let barY = scene.isHighway ? top + 30 : top + 26
        let barRight: CGFloat = scene.then != nil ? size.width - 150 : size.width - 22
        if barRight - x > 80 {
            let bar = CGRect(x: x, y: barY, width: barRight - x, height: 14)
            roundRect(ctx, bar, 7, fill: CGColor(red: 1, green: 1, blue: 1, alpha: 0.18), stroke: nil, line: 0)
            let filled = CGRect(x: bar.minX, y: bar.minY, width: max(14, bar.width * CGFloat(min(max(scene.progress, 0), 1))), height: bar.height)
            roundRect(ctx, filled, 7, fill: accent, stroke: nil, line: 0)
        }
        if let then = scene.then {
            drawText("then", regularFont(26), dim, at: CGPoint(x: size.width - 132, y: top + 14), align: .left, ctx)
            drawManeuver(then, in: CGRect(x: size.width - 70, y: top, width: 52, height: 62), ctx, thin: true)
        }
        if !scene.eta.isEmpty {
            drawText(scene.eta, regularFont(26), dim, at: CGPoint(x: size.width - 22, y: bottom - 30), align: .right, ctx)
        }
    }

    // MARK: arrows

    /// A road-style arrow: a stem coming up from the bottom that turns toward the maneuver.
    static func drawManeuver(_ m: Maneuver, in box: CGRect, _ ctx: CGContext, color: CGColor = white, thin: Bool = false) {
        let w = thin ? max(5, box.width * 0.12) : box.width * 0.14
        let head = w * 2.4
        let cx = box.midX, bottom = box.maxY
        ctx.saveGState()
        defer { ctx.restoreGState() }
        ctx.setLineCap(.butt)
        ctx.setLineJoin(.round)
        ctx.setLineWidth(w)

        switch m {
        case .roundabout(let exit):
            let r = min(box.width, box.height) * 0.26
            let c = CGPoint(x: cx, y: box.midY + r * 0.2)
            ctx.setStrokeColor(dim)
            ctx.addEllipse(in: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r)); ctx.strokePath()
            ctx.setStrokeColor(color)
            ctx.move(to: CGPoint(x: cx, y: bottom)); ctx.addLine(to: CGPoint(x: cx, y: c.y + r)); ctx.strokePath()
            // Around counter-clockwise (driving on the right) to the exit at the top.
            ctx.addArc(center: c, radius: r, startAngle: .pi / 2, endAngle: -.pi / 2, clockwise: false); ctx.strokePath()
            arrow(ctx, from: CGPoint(x: cx, y: c.y - r), angle: 0, length: r * 0.9, head: head, color: color)
            if let exit, !thin {
                drawText("\(exit)", boldFont(r * 0.9), color, at: CGPoint(x: c.x, y: c.y - r * 0.5), align: .center, ctx)
            }
            return
        case .arrive(let side):
            // A pin, with the side of the road it's on.
            let r = min(box.width, box.height) * 0.2
            let px = side == true ? cx - r * 1.3 : side == false ? cx + r * 1.3 : cx
            let c = CGPoint(x: px, y: box.minY + r * 1.6)
            ctx.setStrokeColor(dim)
            ctx.move(to: CGPoint(x: cx, y: bottom)); ctx.addLine(to: CGPoint(x: cx, y: box.minY + r)); ctx.strokePath()
            ctx.setFillColor(color)
            ctx.move(to: CGPoint(x: c.x, y: c.y + r * 2.2))
            ctx.addArc(center: c, radius: r, startAngle: .pi * 0.75, endAngle: .pi * 0.25, clockwise: false)
            ctx.closePath(); ctx.fillPath()
            ctx.setFillColor(black)
            ctx.fillEllipse(in: CGRect(x: c.x - r * 0.4, y: c.y - r * 0.4, width: r * 0.8, height: r * 0.8))
            return
        case .merge(let left):
            // His lane joins the road: a grey road straight up, his line curving into it.
            ctx.setStrokeColor(dim)
            ctx.move(to: CGPoint(x: cx, y: bottom)); ctx.addLine(to: CGPoint(x: cx, y: box.minY + head)); ctx.strokePath()
            ctx.setStrokeColor(color)
            let startX = cx + (left ? box.width * 0.35 : -box.width * 0.35)
            ctx.move(to: CGPoint(x: startX, y: bottom))
            ctx.addCurve(to: CGPoint(x: cx, y: box.midY - box.height * 0.1),
                         control1: CGPoint(x: startX, y: box.midY + box.height * 0.1),
                         control2: CGPoint(x: cx, y: box.midY + box.height * 0.05))
            ctx.strokePath()
            arrow(ctx, from: CGPoint(x: cx, y: box.midY - box.height * 0.1), angle: 0,
                  length: box.height * 0.5 - head - box.height * 0.1 + 1, head: head, color: color, stemOnly: false)
            return
        case .exit, .keep:
            // The road he's leaving carries on, grey; his branch leaves it.
            ctx.setStrokeColor(dim)
            ctx.move(to: CGPoint(x: cx, y: bottom)); ctx.addLine(to: CGPoint(x: cx, y: box.minY + head)); ctx.strokePath()
        case .uturn(let left):
            let r = box.width * 0.2
            let sx = cx + (left ? r : -r)
            let top = box.minY + box.height * 0.3
            ctx.setStrokeColor(color)
            ctx.move(to: CGPoint(x: sx, y: bottom))
            ctx.addLine(to: CGPoint(x: sx, y: top))
            ctx.addArc(center: CGPoint(x: cx, y: top), radius: r, startAngle: left ? 0 : .pi, endAngle: left ? .pi : 0, clockwise: left)
            ctx.addLine(to: CGPoint(x: cx + (left ? -r : r), y: top + box.height * 0.22))
            ctx.strokePath()
            arrowHead(ctx, tip: CGPoint(x: cx + (left ? -r : r), y: top + box.height * 0.22 + head * 0.8), angle: 180, head: head, color: color)
            return
        default:
            break
        }

        // One road-shaped stroke: up from the bottom, round the corner, out to the head.
        let angle = m.angle
        let a = angle * .pi / 180
        let dir = CGPoint(x: sin(a), y: -cos(a))
        let side: CGFloat = angle < 0 ? 1 : angle > 0 ? -1 : 0      // the stem sits opposite the turn
        let sharp = abs(angle) > 100, square = abs(angle) > 60
        let headSize = w * 2.1
        let stemX = cx + side * box.width * (sharp ? 0.22 : square ? 0.26 : 0.16)
        let cornerY = box.minY + box.height * (sharp ? 0.30 : square ? 0.40 : 0.55)
        let corner = CGPoint(x: stemX, y: cornerY)
        let reach = sharp ? box.height * 0.55 : square ? box.width * 0.62 : box.height * 0.5
        let tip = CGPoint(x: corner.x + dir.x * reach, y: corner.y + dir.y * reach)
        let neck = CGPoint(x: tip.x - dir.x * headSize * 0.85, y: tip.y - dir.y * headSize * 0.85)
        ctx.setStrokeColor(color)
        ctx.setLineJoin(.round)
        ctx.move(to: CGPoint(x: stemX, y: bottom))
        if angle == 0 {
            ctx.addLine(to: neck)
        } else {
            // The corner's radius has to fit between the corner and the head, or the arc overshoots.
            let inner = (180 - abs(angle)) / 2 * .pi / 180
            let toNeck = hypot(neck.x - corner.x, neck.y - corner.y)
            ctx.addArc(tangent1End: corner, tangent2End: neck, radius: min(w * 1.6, 0.8 * toNeck * tan(inner)))
            ctx.addLine(to: neck)
        }
        ctx.strokePath()
        arrowHead(ctx, tip: tip, angle: angle, head: headSize, color: color)
    }

    /// The arrow on a green sign: a bold diagonal up and out.
    private static func drawSignArrow(_ m: Maneuver, in box: CGRect, _ ctx: CGContext) {
        let left: Bool
        switch m {
        case .exit(let l), .keep(let l), .slight(let l), .turn(let l), .sharp(let l), .merge(let l): left = l
        default:
            drawManeuver(m, in: box, ctx); return
        }
        if case .merge = m { drawManeuver(m, in: box, ctx); return }
        let w: CGFloat = 20, head: CGFloat = 54
        let start = CGPoint(x: left ? box.maxX - 22 : box.minX + 22, y: box.maxY)
        arrow(ctx, from: start, angle: left ? -38 : 38, length: box.height - 10, head: head, color: white, joinWidth: w, width: w)
    }

    /// A line from `from` at `angle` (degrees from up) ending in a head; the line stops short
    /// of the tip so the head's point is sharp.
    private static func arrow(_ ctx: CGContext, from: CGPoint, angle: CGFloat, length: CGFloat, head: CGFloat, color: CGColor,
                              stemOnly: Bool = false, joinWidth: CGFloat? = nil, width: CGFloat? = nil) {
        let a = angle * .pi / 180
        let dir = CGPoint(x: sin(a), y: -cos(a))
        let tip = CGPoint(x: from.x + dir.x * length, y: from.y + dir.y * length)
        let neck = CGPoint(x: tip.x - dir.x * head * 0.8, y: tip.y - dir.y * head * 0.8)
        ctx.saveGState()
        if let width { ctx.setLineWidth(width) }
        ctx.setStrokeColor(color)
        ctx.setLineCap(.butt)
        ctx.move(to: from)
        ctx.addLine(to: neck)
        ctx.strokePath()
        // Round the corner where the stem meets the turn.
        if let joinWidth {
            ctx.setFillColor(color)
            let r = (width ?? joinWidth) / 2
            ctx.fillEllipse(in: CGRect(x: from.x - r, y: from.y - r, width: 2 * r, height: 2 * r))
        }
        ctx.restoreGState()
        if !stemOnly { arrowHead(ctx, tip: tip, angle: angle, head: head, color: color) }
    }

    private static func arrowHead(_ ctx: CGContext, tip: CGPoint, angle: CGFloat, head: CGFloat, color: CGColor) {
        let a = angle * .pi / 180
        let dir = CGPoint(x: sin(a), y: -cos(a))
        let perp = CGPoint(x: -dir.y, y: dir.x)
        let base = CGPoint(x: tip.x - dir.x * head, y: tip.y - dir.y * head)
        ctx.setFillColor(color)
        ctx.move(to: tip)
        ctx.addLine(to: CGPoint(x: base.x + perp.x * head * 0.62, y: base.y + perp.y * head * 0.62))
        ctx.addLine(to: CGPoint(x: base.x - perp.x * head * 0.62, y: base.y - perp.y * head * 0.62))
        ctx.closePath()
        ctx.fillPath()
    }

    // MARK: route shields

    /// Draws a shield with its top-left at `origin`; returns its width.
    private static func drawShield(_ shield: Shield, at origin: CGPoint, height h: CGFloat, _ ctx: CGContext) -> CGFloat {
        let numberFont = boldFont(shield.number.count > 2 ? h * 0.38 : h * 0.46)
        let w = max(h * 0.92, textWidth(shield.number, numberFont) + h * 0.36)
        let r = CGRect(x: origin.x, y: origin.y + (shield.direction == nil ? 0 : 0), width: w, height: h)
        switch shield.kind {
        case .interstate:
            let path = interstatePath(r)
            ctx.addPath(path); ctx.setFillColor(white); ctx.fillPath()
            let inner = interstatePath(r.insetBy(dx: 3, dy: 3))
            ctx.saveGState()
            ctx.addPath(inner); ctx.clip()
            ctx.setFillColor(interstateBlue); ctx.fill(r)
            ctx.setFillColor(interstateRed); ctx.fill(CGRect(x: r.minX, y: r.minY, width: r.width, height: r.height * 0.27))
            ctx.restoreGState()
            drawText(shield.number, numberFont, white, at: CGPoint(x: r.midX, y: r.minY + r.height * 0.34), align: .center, ctx)
        case .us:
            let path = interstatePath(r)
            ctx.addPath(path); ctx.setFillColor(white); ctx.fillPath()
            ctx.addPath(interstatePath(r.insetBy(dx: 4, dy: 4))); ctx.setStrokeColor(black); ctx.setLineWidth(2.5); ctx.strokePath()
            drawText(shield.number, numberFont, black, at: CGPoint(x: r.midX, y: r.minY + r.height * 0.22), align: .center, ctx)
        case .state:
            roundRect(ctx, r, h * 0.16, fill: white, stroke: nil, line: 0)
            roundRect(ctx, r.insetBy(dx: 4, dy: 4), h * 0.12, fill: nil, stroke: black, line: 2.5)
            drawText(shield.number, numberFont, black, at: CGPoint(x: r.midX, y: r.minY + r.height * 0.22), align: .center, ctx)
        }
        var width = w
        if let d = shield.direction {
            let font = boldFont(h * 0.34)
            drawText(d, font, white, at: CGPoint(x: r.maxX + 8, y: r.minY + h * 0.3), align: .left, ctx)
            width += 8 + textWidth(d, font)
        }
        return width
    }

    private static func interstatePath(_ r: CGRect) -> CGPath {
        let p = CGMutablePath()
        let dip = r.height * 0.08
        p.move(to: CGPoint(x: r.minX, y: r.minY + dip))
        p.addQuadCurve(to: CGPoint(x: r.midX, y: r.minY + dip * 0.6), control: CGPoint(x: r.minX + r.width * 0.25, y: r.minY - dip * 0.4))
        p.addQuadCurve(to: CGPoint(x: r.maxX, y: r.minY + dip), control: CGPoint(x: r.maxX - r.width * 0.25, y: r.minY - dip * 0.4))
        p.addCurve(to: CGPoint(x: r.midX, y: r.maxY), control1: CGPoint(x: r.maxX + r.width * 0.06, y: r.minY + r.height * 0.6),
                   control2: CGPoint(x: r.midX + r.width * 0.3, y: r.maxY - r.height * 0.08))
        p.addCurve(to: CGPoint(x: r.minX, y: r.minY + dip), control1: CGPoint(x: r.midX - r.width * 0.3, y: r.maxY - r.height * 0.08),
                   control2: CGPoint(x: r.minX - r.width * 0.06, y: r.minY + r.height * 0.6))
        p.closeSubpath()
        return p
    }

    // MARK: text

    static func boldFont(_ size: CGFloat) -> CTFont {
        CTFontCreateUIFontForLanguage(.emphasizedSystem, size, nil) ?? CTFontCreateWithName("Helvetica-Bold" as CFString, size, nil)
    }

    static func regularFont(_ size: CGFloat) -> CTFont {
        CTFontCreateUIFontForLanguage(.system, size, nil) ?? CTFontCreateWithName("Helvetica" as CFString, size, nil)
    }

    private static func line(_ text: String, _ font: CTFont, _ color: CGColor) -> CTLine {
        let attrs: [NSAttributedString.Key: Any] = [
            NSAttributedString.Key(kCTFontAttributeName as String): font,
            NSAttributedString.Key(kCTForegroundColorAttributeName as String): color,
        ]
        return CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: attrs))
    }

    static func textWidth(_ text: String, _ font: CTFont) -> CGFloat {
        CGFloat(CTLineGetTypographicBounds(line(text, font, white), nil, nil, nil))
    }

    /// The largest font from `start` down to `min` that fits; at `min`, the text is clipped with "…".
    private static func fittedFont(_ text: String, maxWidth: CGFloat, start: CGFloat, min: CGFloat) -> CTFont {
        var size = start
        while size > min && textWidth(text, boldFont(size)) > maxWidth { size -= 2 }
        return boldFont(size)
    }

    private static func wrap(_ text: String, maxWidth: CGFloat, font: CTFont, maxLines: Int) -> [String] {
        var lines: [String] = []
        var current = ""
        for word in text.split(separator: " ") {
            let trial = current.isEmpty ? String(word) : current + " " + word
            if textWidth(trial, font) <= maxWidth || current.isEmpty {
                current = trial
            } else {
                lines.append(current)
                current = String(word)
            }
        }
        if !current.isEmpty { lines.append(current) }
        if lines.count > maxLines {
            lines = Array(lines.prefix(maxLines))
            lines[maxLines - 1] += "…"
        }
        return lines
    }

    enum Align { case left, center, right }

    /// Draws one line with its top at `at.y` (top-left-origin context).
    static func drawText(_ text: String, _ font: CTFont, _ color: CGColor, at: CGPoint, align: Align, _ ctx: CGContext) {
        let l = line(text, font, color)
        let width = CGFloat(CTLineGetTypographicBounds(l, nil, nil, nil))
        let x = align == .left ? at.x : align == .center ? at.x - width / 2 : at.x - width
        ctx.saveGState()
        // CoreText draws bottom-up: flip locally around the baseline.
        let baseline = at.y + CTFontGetAscent(font)
        ctx.textMatrix = .identity
        ctx.translateBy(x: x, y: baseline)
        ctx.scaleBy(x: 1, y: -1)
        ctx.textPosition = .zero
        CTLineDraw(l, ctx)
        ctx.restoreGState()
    }

    private static func roundRect(_ ctx: CGContext, _ r: CGRect, _ radius: CGFloat, fill: CGColor?, stroke: CGColor?, line: CGFloat) {
        let path = CGPath(roundedRect: r, cornerWidth: min(radius, r.width / 2), cornerHeight: min(radius, r.height / 2), transform: nil)
        if let fill { ctx.addPath(path); ctx.setFillColor(fill); ctx.fillPath() }
        if let stroke { ctx.addPath(path); ctx.setStrokeColor(stroke); ctx.setLineWidth(line); ctx.strokePath() }
    }
}
