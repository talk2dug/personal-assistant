import Foundation
import MapKit

// The turn-by-turn decisions, apart from the phone: no UIKit, no audio, no location manager.
// Navigator feeds it fixes and acts on what comes back; ios_app/tools/drive_sim.swift replays
// a drive along a real Apple Maps route through the same code on the Mac.
//
// Where he is is measured as distance driven along the route, and it only moves forward. The
// first version picked "the step whose road is nearest" and moved on within 20 m of a turn.
// On his first drive home (2026-11-29) that ran a turn ahead (near a corner the next road is
// about as close as this one, and GPS lags a second at speed) and skipped the highway exit
// (the ramp runs right alongside the highway). Now a turn is behind him only once he's 25 m
// along the road after it, and distances are measured along the road.
//
// The rest of that first drive, and two more (2026-11-30/12-01), were a different bug: MKRoute
// step instructions describe the turn at the END of the step's road, and every maneuver was
// placed at its start, one step early. On the highway that's miles early: "Take exit 181B"
// came as he merged onto I-64 and the exit itself got the next step's prompt.

/// The route as one line, with how far along it each maneuver comes.
struct Track {
    private(set) var points: [MKMapPoint] = []
    /// Metres along the route at each point.
    private(set) var along: [Double] = []
    /// Each step with an instruction, by where along the route its maneuver is.
    private(set) var maneuvers: [(step: Int, at: Double)] = []
    var total: Double { along.last ?? 0 }

    init() {}

    /// Step polylines and instructions, in route order (MKRoute.steps).
    init(steps: [(line: MKPolyline, instructions: String)]) {
        for (index, step) in steps.enumerated() {
            let pts = step.line.points()
            for i in 0..<step.line.pointCount {
                let p = pts[i]
                if let last = points.last {
                    let gap = last.distance(to: p)
                    if gap < 0.5 { continue }       // a step starts where the last one ended
                    along.append(total + gap)
                } else {
                    along.append(0)
                }
                points.append(p)
            }
            // A step's instruction is the maneuver at the END of its polyline: step 7 of his
            // drive to work runs 8.8 km along I-64 and says "Take exit 181B onto Parham Rd".
            if !step.instructions.isEmpty { maneuvers.append((index, total)) }
        }
    }

    init(_ route: MKRoute) {
        self.init(steps: route.steps.map { ($0.polyline, $0.instructions) })
    }

    /// The nearest point of the route between two distances along it: (metres along, metres off).
    func project(_ p: MKMapPoint, from lo: Double, to hi: Double) -> (s: Double, off: Double)? {
        guard points.count > 1 else { return nil }
        var best: (s: Double, off: Double)?
        for i in 0..<(points.count - 1) where along[i + 1] >= lo && along[i] <= hi {
            let a = points[i], b = points[i + 1]
            let dx = b.x - a.x, dy = b.y - a.y
            let len = dx * dx + dy * dy
            let t = len == 0 ? 0 : max(0, min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len))
            let off = p.distance(to: MKMapPoint(x: a.x + t * dx, y: a.y + t * dy))
            if best == nil || off < best!.off {
                best = (along[i] + t * (along[i + 1] - along[i]), off)
            }
        }
        return best
    }

    /// The point `s` metres along the route (for the simulator).
    func point(at s: Double) -> MKMapPoint {
        guard let i = along.lastIndex(where: { $0 <= s }), i < points.count - 1 else { return points.last ?? MKMapPoint() }
        let t = (s - along[i]) / max(along[i + 1] - along[i], 0.001)
        return MKMapPoint(x: points[i].x + t * (points[i + 1].x - points[i].x),
                          y: points[i].y + t * (points[i + 1].y - points[i].y))
    }
}

/// What one GPS fix means for him.
struct GuidanceUpdate {
    enum State { case following, offRoute, reroute, arrived }
    var state: State = .following
    /// Something to say now.
    var say: String?
    /// The next maneuver's step index, or nil on the last leg.
    var nextStep: Int?
    /// Metres along the road to it (or to the destination on the last leg).
    var toTurn: Double = 0
    var remaining: Double = 0
    /// Whether the glasses should show the turn card now.
    var showCard = false
}

struct Guidance {
    let track: Track
    let instructions: [String]
    /// Metres along the route he has driven: only ever moves forward.
    private(set) var progress: Double?
    // Which maneuvers have had each prompt (a "then" can cover two at once).
    private var spokenEarly: Set<Int> = []
    private var spokenFar: Set<Int> = []
    private var spokenNear: Set<Int> = []
    private var spokenNow: Set<Int> = []
    /// Maneuvers that got any spoken warning ahead of the turn (not just marked done).
    private var warned: Set<Int> = []
    private var offRoute = 0
    private var arrived = false

    init(track: Track, instructions: [String]) {
        self.track = track
        self.instructions = instructions
        // The first turn is said in "Starting directions to..." (firstInstruction): with its
        // distance when it's a way off, leaving only the prompt at the turn; once and for all
        // when it's right there.
        if let first = track.maneuvers.first {
            spokenEarly.insert(first.step)
            spokenFar.insert(first.step)
            warned.insert(first.step)
            if let then = followedClosely(first.step) { warned.insert(then.step) }
        }
        if let first = track.maneuvers.first, first.at < 50 {
            spokenNear.insert(first.step)
            spokenNow.insert(first.step)
            if track.maneuvers.count > 1, track.maneuvers[1].at - first.at < 60 {
                spokenEarly.insert(track.maneuvers[1].step)     // said with it, as "..., then ..."
                spokenFar.insert(track.maneuvers[1].step)
                spokenNear.insert(track.maneuvers[1].step)
            }
        }
    }

    /// Two maneuvers this close together get one prompt: "turn left, then turn right".
    static let thenGap = 150.0

    /// The maneuver right after `step`, if it comes within thenGap of it.
    private func followedClosely(_ step: Int) -> (step: Int, at: Double)? {
        guard let i = track.maneuvers.firstIndex(where: { $0.step == step }), i + 1 < track.maneuvers.count else { return nil }
        let (this, next) = (track.maneuvers[i], track.maneuvers[i + 1])
        return next.at - this.at < Self.thenGap ? next : nil
    }

    private func withThen(_ text: String, after step: Int) -> String {
        guard let then = followedClosely(step) else { return text }
        let more = instructions[then.step]
        return "\(text), then \(more.prefix(1).lowercased())\(more.dropFirst())"
    }

    init(_ route: MKRoute) {
        self.init(track: Track(route), instructions: route.steps.map(\.instructions))
    }

    var firstInstruction: String {
        guard let first = track.maneuvers.first else { return "" }
        let text = withThen(instructions[first.step], after: first.step)
        return first.at < 50 ? text : "In \(Self.spoken(first.at)), \(text.prefix(1).lowercased())\(text.dropFirst())"
    }

    /// The next maneuver ahead of `driven`: a turn counts as behind him only once he's 25 m
    /// along the road after it (GPS wobble nudges the measured position a few metres ahead).
    func nextManeuver(after driven: Double) -> (step: Int, at: Double)? {
        let m = track.maneuvers
        for (i, this) in m.enumerated() {
            // Two turns 24 m apart: the first is behind him halfway to the second.
            let gap = i + 1 < m.count ? m[i + 1].at - this.at : .infinity
            if this.at + min(25, gap / 2) > driven { return this }
        }
        return nil
    }

    private func spokenNearBefore(_ step: Int) -> Bool { warned.contains(step) }

    private func lowerFirst(_ text: String) -> String { text.prefix(1).lowercased() + text.dropFirst() }

    /// The short form said at the turn itself: "Turn right onto Broad St" → "Turn right now",
    /// "Take exit 181B onto Parham Rd North" → "Take exit 181B now".
    static func atTurn(_ instruction: String) -> String {
        var short = instruction
        for cut in [" onto ", " to ", " toward ", " towards ", " on "] {
            if let r = short.range(of: cut) { short = String(short[..<r.lowerBound]) }
        }
        return short + " now"
    }

    mutating func update(_ here: MKMapPoint, speed rawSpeed: Double) -> GuidanceUpdate {
        var out = GuidanceUpdate()
        guard !arrived else { out.state = .arrived; return out }
        let speed = max(rawSpeed, 0)

        // Find him on the route: just ahead of where he was (a window sized to his speed), or
        // anywhere ahead for the first fix and after a gap in the signal.
        var hit: (s: Double, off: Double)?
        if let progress {
            hit = track.project(here, from: progress - 40, to: progress + max(250, speed * 6 + 150))
        }
        if hit == nil || hit!.off > 60 {
            if let wide = track.project(here, from: progress ?? 0, to: track.total), wide.off < 40 {
                hit = wide
            }
        }
        guard let hit, hit.off <= 60 else {
            offRoute += 1
            out.state = offRoute >= 3 ? .reroute : .offRoute
            if offRoute >= 3 { offRoute = 0 }
            return out
        }
        offRoute = 0
        // Forward only, and no faster than he could drive: a noisy fix can't leap him ahead.
        let driven = progress.map { max($0, min(hit.s, $0 + speed * 2 + 15)) } ?? hit.s
        progress = driven
        // Where he'll be by the time a prompt is heard: GPS is a second behind, speech takes one.
        let ahead = driven + speed * 1.5
        out.remaining = max(track.total - driven, 0)

        if out.remaining < 40 {
            arrived = true
            out.state = .arrived
            out.showCard = true
            return out
        }
        // The last maneuver is Apple's "The destination is on your left", at the very end.
        guard let next = nextManeuver(after: driven) else {
            out.toTurn = out.remaining
            out.showCard = out.remaining < 400
            return out
        }

        let text = instructions[next.step]
        let distance = max(next.at - ahead, 0)
        out.nextStep = next.step
        out.toTurn = max(next.at - driven, 0)

        // Like Apple Maps (his ask, 2026-12-04): an early prompt at highway speed (an exit needs
        // the lane change), one well ahead, "In 300 feet, ..." as it comes up, and a short one
        // right at the turn ("Turn right now", "Take exit 181B now"). Each scales with speed.
        let early = 2_000.0
        let far = max(400, speed * 35)
        let near = max(120, speed * 10)
        let now = max(25, speed * 2)
        let isArrival = next.at >= track.total - 1
        if speed > 20 && distance < early && distance > far + 400 && !spokenEarly.contains(next.step) {
            spokenEarly.insert(next.step)
            out.say = "In \(Self.spoken(distance)), \(text)"
        } else if distance < far && distance > near + 150 && !spokenFar.contains(next.step) {
            spokenFar.insert(next.step)
            spokenEarly.insert(next.step)
            out.say = "In \(Self.spoken(distance)), \(text)"
        } else if distance <= near && distance > now + 40 && !spokenNear.contains(next.step) {
            spokenNear.insert(next.step)
            spokenFar.insert(next.step)
            spokenEarly.insert(next.step)
            out.say = "In \(Self.spoken(distance)), \(lowerFirst(withThen(text, after: next.step)))"
            if let then = followedClosely(next.step), then.at - next.at < near {
                // Too close for prompts of its own ahead of time: the "then" was them.
                spokenEarly.insert(then.step)
                spokenFar.insert(then.step)
                spokenNear.insert(then.step)
            }
        } else if distance <= now && !spokenNow.contains(next.step) {
            spokenNow.insert(next.step)
            spokenNear.insert(next.step)
            spokenFar.insert(next.step)
            spokenEarly.insert(next.step)
            if isArrival {
                out.say = text                                  // "The destination is on your left"
            } else if !spokenNearBefore(next.step) {
                out.say = withThen(text, after: next.step)      // no warning got in: say it all now
            } else {
                out.say = Self.atTurn(text)
            }
            if !isArrival, let then = followedClosely(next.step), then.at - next.at < 80 {
                // The next turn comes straight after: it can't get a "now" of its own in time.
                let more = instructions[then.step]
                if !(out.say ?? "").contains(", then ") { out.say! += ", then \(lowerFirst(more))" }
                spokenEarly.insert(then.step); spokenFar.insert(then.step)
                spokenNear.insert(then.step); spokenNow.insert(then.step)
            }
        }
        if out.say != nil {
            warned.insert(next.step)
            // A "then" in a warning covers the next turn's warning too.
            if out.say!.contains(", then "), let then = followedClosely(next.step) { warned.insert(then.step) }
        }
        // The card shows from a little before the first prompt until the turn is behind him.
        out.showCard = distance < max(600, speed * 45)
        return out
    }

    // MARK: formatting

    private static let shortFormatter: MKDistanceFormatter = {
        let f = MKDistanceFormatter()
        f.unitStyle = .abbreviated
        f.units = .imperial
        return f
    }()

    private static let fullFormatter: MKDistanceFormatter = {
        let f = MKDistanceFormatter()
        f.unitStyle = .full
        f.units = .imperial
        return f
    }()

    /// Apple's instruction text as Apple Maps says it aloud: "Take exit 181B onto N Parham Rd"
    /// → "Take exit 181B onto North Parham Road", "I-64 W" → "I 64 West", "SR-161" → "State Route 161".
    /// The glasses' card keeps the short form.
    static func speakable(_ text: String) -> String {
        var s = text
        let rules: [(String, String)] = [
            (#"\bI-(\d+)"#, "I $1"),
            (#"\b(\d+)(?: [A-Z] -)+ [A-Z]\b"#, "$1"),          // "exit 43 D - C - B - A" → "exit 43"
            (#"\bSR-(\d+)"#, "State Route $1"),
            (#"\b(?:VA|Va)-(\d+)"#, "Virginia $1"),
            (#"\bNE\b"#, "Northeast"), (#"\bNW\b"#, "Northwest"),
            (#"\bSE\b"#, "Southeast"), (#"\bSW\b"#, "Southwest"),
            (#"\bN\b"#, "North"), (#"\bS\b"#, "South"), (#"\bE\b"#, "East"), (#"\bW\b"#, "West"),
            (#"\bRd\b"#, "Road"), (#"\bSt\b"#, "Street"), (#"\bAve\b"#, "Avenue"),
            (#"\bBlvd\b"#, "Boulevard"), (#"\bDr\b"#, "Drive"), (#"\bPkwy\b"#, "Parkway"),
            (#"\bHwy\b"#, "Highway"), (#"\bTpke\b"#, "Turnpike"), (#"\bLn\b"#, "Lane"),
            (#"\bCt\b"#, "Court"), (#"\bPl\b"#, "Place"), (#"\bCir\b"#, "Circle"),
            (#"\bExpy\b"#, "Expressway"), (#"\bFwy\b"#, "Freeway"), (#"\bTer\b"#, "Terrace"),
            (#"\bMt\b"#, "Mount"), (#"\bFt\b"#, "Fort"),
            (#"\bUS-(\d+)"#, "U.S. $1"),                  // after the compass letters, or "U.S." gets "South"
        ]
        for (pattern, replacement) in rules {
            s = s.replacingOccurrences(of: pattern, with: replacement, options: .regularExpression)
        }
        return s
    }

    static func short(_ metres: Double) -> String { shortFormatter.string(fromDistance: metres) }

    static func spoken(_ metres: Double) -> String {
        let miles = metres / 1609.34
        if miles >= 0.4 && miles < 0.6 { return "half a mile" }
        if miles >= 0.2 && miles < 0.3 { return "a quarter mile" }
        return fullFormatter.string(fromDistance: metres)
    }
}
