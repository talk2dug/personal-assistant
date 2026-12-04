// Replays a drive along a real Apple Maps route through Guidance.swift, the same code the
// phone runs, and prints every prompt with where the car really was when it was spoken.
//
//   cd ios_app
//   swiftc -O tools/drive_sim/main.swift Jarvis/Guidance.swift -o /tmp/drive_sim
//   /tmp/drive_sim "Short Pump Town Center, VA" "Virginia Center Commons, VA"
//
// The car follows the route at road-like speeds (faster on long steps, slowing for turns);
// each GPS fix is where it was a second earlier, plus a few metres of noise. It checks the
// two things that went wrong on the first drive home: every maneuver gets a prompt before
// the car reaches it, and the guidance never moves on to a turn before the last one is done.
import Foundation
import MapKit

func find(_ query: String) async throws -> MKMapItem {
    // "37.56,-77.43": straight to the coordinates (a saved place), no search.
    let parts = query.split(separator: ",").compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
    if parts.count == 2 {
        return MKMapItem(location: CLLocation(latitude: parts[0], longitude: parts[1]), address: nil)
    }
    let request = MKLocalSearch.Request()
    request.naturalLanguageQuery = query
    guard let item = try await MKLocalSearch(request: request).start().mapItems.first else {
        throw NSError(domain: "drive_sim", code: 1, userInfo: [NSLocalizedDescriptionKey: "can't find \(query)"])
    }
    return item
}

let args = CommandLine.arguments
let from = args.count > 1 ? args[1] : "Short Pump Town Center, VA"
let to = args.count > 2 ? args[2] : "Virginia Center Commons, VA"
let noise = args.count > 3 ? Double(args[3]) ?? 6 : 6
let runs = args.count > 4 ? Int(args[4]) ?? 1 : 1
let verbose = args.count > 5

let request = MKDirections.Request()
request.source = try await find(from)
request.destination = try await find(to)
request.transportType = .automobile
guard let route = try await MKDirections(request: request).calculate().routes.first else {
    print("no route"); exit(1)
}

let template = Guidance(route)
var guidance = template
let track = guidance.track
print(String(format: "Route %@ -> %@: %.1f mi, %d maneuvers\n", from, to, track.total / 1609.34, track.maneuvers.count))
for m in track.maneuvers {
    print(String(format: "  @%6.0f m  step %2d  %@", m.at, m.step, guidance.instructions[m.step]))
}
print("")

// Speed for the stretch the car is on: highway-ish on long steps, slowing near each turn.
let stepStarts = track.maneuvers.map(\.at)
func speed(at s: Double) -> Double {
    let nextTurn = stepStarts.first { $0 > s } ?? track.total
    let prevTurn = stepStarts.last { $0 <= s } ?? 0
    let leg = nextTurn - prevTurn
    let cruise = leg > 3_000 ? 29.0 : leg > 800 ? 20.0 : 12.0      // ~65 / 45 / 27 mph
    let toTurn = nextTurn - s
    return toTurn < 80 ? min(cruise, 8) : toTurn < 300 ? min(cruise, 15) : cruise
}

var failures = 0
for run in 1...runs {
guidance = template
var s = 0.0
var t = 0
var history: [Double] = [0]
if runs == 1 { print("start: Starting directions. \(Guidance.speakable(guidance.firstInstruction))") }
var prompts: [Int: [(Double, String)]] = [:]      // step -> (true metres before it, text)
var problems: [String] = []
var lastNext: Int? = nil

func gaussian() -> Double {
    let u = Double.random(in: 0.0001..<1), v = Double.random(in: 0..<1)
    return sqrt(-2 * log(u)) * cos(2 * .pi * v)
}

while s < track.total {
    let v = speed(at: s)
    s = min(s + v, track.total)
    t += 1
    history.append(s)
    // The fix: where it was a second ago, a few metres off in a random direction.
    let lagged = history[max(history.count - 2, 0)]
    var p = track.point(at: lagged)
    let metresPerPoint = 1 / MKMetersPerMapPointAtLatitude(p.coordinate.latitude)
    p = MKMapPoint(x: p.x + gaussian() * noise * metresPerPoint, y: p.y + gaussian() * noise * metresPerPoint)

    let out = guidance.update(p, speed: v)
    if out.state == .offRoute || out.state == .reroute {
        if runs == 1 { print(String(format: "t=%4ds  off the route (%@) at %.0f m", t, "\(out.state)", s)) }
        continue
    }
    if out.nextStep != lastNext && out.state != .arrived {      // arriving is within 40 m by design
        if verbose {
            print(String(format: "t=%4ds  true %.0f m, guidance at %.0f m: next step %@", t, s, guidance.progress ?? -1,
                         out.nextStep.map(String.init) ?? "-"))
        }
        // The guidance moved on: the turn it moved past must be behind the car by now.
        // (A few metres is within the car's own length at the corner; more is the old bug.)
        if let previous = lastNext, let at = track.maneuvers.first(where: { $0.step == previous })?.at, s < at - 5 {
            problems.append(String(format: "t=%ds moved past step %d %.0f m BEFORE reaching it", t, previous, at - s))
        }
        lastNext = out.nextStep
    }
    if let line = out.say, let step = out.nextStep, let at = track.maneuvers.first(where: { $0.step == step })?.at {
        let before = at - s
        prompts[step, default: []].append((before, line))
        if runs == 1 { print(String(format: "t=%4ds  %5.1f mph  %6.0f m before step %2d: %@", t, v * 2.237, before, step, line)) }
        if before < 0 { problems.append("step \(step) prompt came \(Int(-before)) m AFTER the turn") }
        // Its "then" covers the next one too, when that's close.
        if line.contains(", then "), let i = track.maneuvers.firstIndex(where: { $0.step == step }), i + 1 < track.maneuvers.count {
            let then = track.maneuvers[i + 1]
            prompts[then.step, default: []].append((then.at - s, line))
        }
    }
    if out.state == .reroute { problems.append("t=\(t)s rerouted while on the route") }
    if out.state == .arrived { if runs == 1 { print("t=\(t)s  arrived") }; break }
}

// Maneuvers at the start are spoken with "Starting directions to..." instead.
let startChain = guidance.firstInstruction.contains(", then ") ? 110.0 : 50.0
let announced = track.maneuvers.filter { $0.at > startChain }.map { (step: $0.step, at: $0.at, text: guidance.instructions[$0.step]) }
for m in announced where prompts[m.step] == nil {
    problems.append("step \(m.step) never announced: \(guidance.instructions[m.step])")
}
for m in announced where !(prompts[m.step] ?? []).contains(where: { $0.0 > 0 && $0.0 < 400 }) {
    problems.append("step \(m.step) had no prompt in the last 400 m before it: \(guidance.instructions[m.step])")
}
// The prompt at the turn itself (his ask, 2026-12-04): the last one before each turn comes
// within ~100 m of it (speed-scaled, so more on a highway exit), and never after.
for m in announced where !m.text.isEmpty {
    let closest = (prompts[m.step] ?? []).map(\.0).filter { $0 > -5 }.min() ?? .infinity
    let limit = 60.0 + 35.0 * 2.5          // the lead at highway speed
    if closest > limit { problems.append(String(format: "step %d: nothing said at the turn (last prompt %.0f m before)", m.step, closest)) }
}
if runs == 1 {
    for m in announced {
        let said = (prompts[m.step] ?? []).sorted { $0.0 > $1.0 }.map { String(format: "%.0f m: %@", $0.0, $0.1) }
        print("step \(m.step): " + said.joined(separator: " | "))
    }
}
if !problems.isEmpty {
    failures += 1
    print("\nrun \(run) PROBLEMS:\n  " + problems.joined(separator: "\n  "))
}
}
print(failures == 0 ? "\nOK: \(runs) run(s), every maneuver announced before it, nothing ran ahead."
                    : "\nFAILED \(failures) of \(runs) runs")
exit(failures == 0 ? 0 : 2)
