import AVFoundation
import CoreLocation
import MapKit
import UIKit

/// One of Jarvis's saved places (assistant/core/db.py places; /api/schedule/places): the
/// same ones he uses to notice arriving and leaving. Apple doesn't let apps read Apple Maps'
/// own favourites, so "home" comes from here.
struct SavedPlace: Decodable, Identifiable, Hashable {
    let id: Int
    let name: String
    let latitude: Double
    let longitude: Double
}

/// What the glasses show as a turn comes up (Glasses.turnCard).
struct NavCard {
    let arrow: UIImage?
    let distance: String
    let instruction: String
    let eta: String
}

/// Turn-by-turn driving directions, for the glasses: Meta's own navigation does walking,
/// cycling and transit, and hands a drive back to the phone.
///
/// - Route: Apple Maps (MKDirections), rerouted when he leaves it.
/// - Position: CoreLocation with the `location` background mode, so it carries on with the
///   phone locked in a mount or a pocket.
/// - Voice: spoken on the phone, which plays in the glasses (they're its Bluetooth headset).
///   Nothing goes through Jarvis's server, so a dead spot doesn't stop the directions.
/// - Display: a turn card only as a turn comes up; blank in between (his choice, 2026-11-29).
///
/// Started from the Drive tab, or by voice: the live socket's `navigate:<destination>` and
/// `navigate_stop` commands (assistant/core/live_voice.py PHONE_COMMANDS).
@MainActor
final class Navigator: NSObject, ObservableObject {
    @Published private(set) var active = false
    @Published private(set) var destinationName = ""
    @Published private(set) var route: MKRoute?
    @Published private(set) var instruction = ""
    @Published private(set) var distanceText = ""
    @Published private(set) var etaText = ""
    @Published private(set) var arrowSymbol = "arrow.up"
    @Published private(set) var status = ""
    @Published private(set) var places: [SavedPlace] = []

    /// The glasses: (directions running, the turn card or nil, a one-line summary).
    var onCard: ((Bool, NavCard?, String) -> Void)?
    /// True while the live conversation owns the audio session (VoiceAudio).
    var audioBusy: () -> Bool = { false }

    private let manager = CLLocationManager()
    private let speech = AVSpeechSynthesizer()
    private var destination: MKMapItem?
    private var stepIndex = 0
    private var spokenFar = -1
    private var spokenNear = -1
    private var offRoute = 0
    private var lastReroute = Date.distantPast
    private var lastLocation: CLLocation?
    private var arrived = false
    private var sessionMine = false

    override init() {
        super.init()
        manager.delegate = self
        manager.activityType = .automotiveNavigation
        manager.desiredAccuracy = kCLLocationAccuracyBestForNavigation
        manager.pausesLocationUpdatesAutomatically = false
        speech.delegate = self
    }

    // MARK: start / stop

    func start(_ query: String) async {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return }
        stop(quietly: true)
        status = "Finding \(query)…"
        if manager.authorizationStatus == .notDetermined { manager.requestWhenInUseAuthorization() }
        manager.allowsBackgroundLocationUpdates = true
        manager.showsBackgroundLocationIndicator = true
        manager.startUpdatingLocation()

        // A fix to search near and route from.
        for _ in 0..<20 where manager.location == nil { try? await Task.sleep(for: .milliseconds(250)) }
        guard let here = manager.location else {
            fail("I can't find where you are. Is Location on for Jarvis?")
            return
        }
        if places.isEmpty { await loadPlaces() }
        if let saved = savedPlace(matching: query) {
            // His own place: straight to its coordinates, no search.
            let item = MKMapItem(location: CLLocation(latitude: saved.latitude, longitude: saved.longitude), address: nil)
            item.name = saved.name
            destination = item
            destinationName = saved.name
        } else {
            let search = MKLocalSearch.Request()
            search.naturalLanguageQuery = query
            search.region = MKCoordinateRegion(center: here.coordinate, latitudinalMeters: 80_000, longitudinalMeters: 80_000)
            guard let item = try? await MKLocalSearch(request: search).start().mapItems.first else {
                fail("I couldn't find \(query).")
                return
            }
            destination = item
            destinationName = item.name ?? query
        }
        guard await calculate(from: here) else { return }
        active = true
        status = ""
        let first = upcoming()?.instructions ?? ""
        say("Starting directions to \(destinationName). \(etaText.isEmpty ? "" : "Arriving \(etaText).") \(first)")
        update(here)
    }

    // MARK: saved places

    func loadPlaces() async {
        do {
            places = try await API.get("/api/schedule/places", as: [SavedPlace].self)
        } catch {
            print("[nav] couldn't load saved places: \(error)")
        }
    }

    /// "home", "my house", "the office", "mom's": a saved place by name, loosely.
    func savedPlace(matching query: String) -> SavedPlace? {
        var q = query.lowercased().trimmingCharacters(in: .whitespacesAndNewlines.union(.punctuationCharacters))
        for prefix in ["my ", "the "] where q.hasPrefix(prefix) { q.removeFirst(prefix.count) }
        let aliases = ["house": "home", "place": "home", "apartment": "home", "office": "work", "job": "work"]
        let wanted = [q, aliases[q]].compactMap { $0 }
        if let exact = places.first(where: { wanted.contains($0.name.lowercased()) }) { return exact }
        // "work" finds a place named "Work - Acme"; "home" finds "Home (apartment)".
        return places.first { p in wanted.contains { p.name.lowercased().hasPrefix($0) } }
    }

    /// Save where the phone is now as a named place (Jarvis uses it for arrive/leave too).
    func saveHere(as name: String) async -> String {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return "Give it a name." }
        if manager.authorizationStatus == .notDetermined { manager.requestWhenInUseAuthorization() }
        manager.requestLocation()
        for _ in 0..<20 where manager.location == nil { try? await Task.sleep(for: .milliseconds(250)) }
        guard let here = manager.location else { return "I can't find where you are." }
        do {
            try await API.post("/api/schedule/places", ["name": name, "latitude": here.coordinate.latitude,
                                                       "longitude": here.coordinate.longitude])
            await loadPlaces()
            return "Saved \(name)."
        } catch {
            return "Couldn't save it: \(error.localizedDescription)"
        }
    }

    func stop(quietly: Bool = false) {
        let wasActive = active
        manager.stopUpdatingLocation()
        manager.allowsBackgroundLocationUpdates = false
        active = false
        route = nil
        destination = nil
        instruction = ""
        distanceText = ""
        etaText = ""
        status = ""
        onCard?(false, nil, "")
        if wasActive && !quietly { say("Directions off.") }
    }

    private func fail(_ message: String) {
        status = message
        say(message)
        manager.stopUpdatingLocation()
    }

    @discardableResult
    private func calculate(from location: CLLocation) async -> Bool {
        guard let destination else { return false }
        let request = MKDirections.Request()
        request.source = MKMapItem.forCurrentLocation()
        request.destination = destination
        request.transportType = .automobile
        do {
            guard let route = try await MKDirections(request: request).calculate().routes.first else {
                fail("I couldn't find a driving route to \(destinationName).")
                return false
            }
            self.route = route
            stepIndex = 0
            spokenFar = -1
            spokenNear = -1
            offRoute = 0
            arrived = false
            return true
        } catch {
            fail("I couldn't get directions: \(error.localizedDescription)")
            return false
        }
    }

    // MARK: following the route

    /// The step whose maneuver comes next: the one after the step being driven.
    private func upcoming() -> MKRoute.Step? {
        guard let steps = route?.steps else { return nil }
        var i = stepIndex + 1
        while i < steps.count && steps[i].instructions.isEmpty { i += 1 }
        return i < steps.count ? steps[i] : nil
    }

    private func update(_ location: CLLocation) {
        lastLocation = location
        guard active, let route, !arrived else { return }
        let steps = route.steps

        // Move on once a step's end (its maneuver point) is behind him. Look ahead a couple of
        // steps, so a missed GPS fix at a short step doesn't strand the guidance.
        var best = stepIndex
        var bestGap = Double.infinity
        for i in stepIndex..<min(stepIndex + 3, steps.count) {
            let gap = Self.distance(from: location, to: steps[i].polyline)
            if gap < bestGap - 5 { best = i; bestGap = gap }
        }
        if best != stepIndex { stepIndex = best }
        let end = Self.endPoint(of: steps[stepIndex].polyline)
        let toTurn = location.distance(from: end)
        if toTurn < 20 && stepIndex < steps.count - 1 {
            stepIndex += 1
        }

        // Off the route for a few fixes running: ask Apple Maps again (at most every 20 s).
        if bestGap > 70 {
            offRoute += 1
            if offRoute >= 3 && Date().timeIntervalSince(lastReroute) > 20 {
                lastReroute = Date()
                say("Rerouting.")
                Task {
                    if await calculate(from: location) { update(location) }
                }
                return
            }
        } else {
            offRoute = 0
        }

        let remaining = location.distance(from: Self.endPoint(of: steps[stepIndex].polyline))
            + steps.dropFirst(stepIndex + 1).reduce(0) { $0 + $1.distance }
        let eta = Date().addingTimeInterval(route.expectedTravelTime * remaining / max(route.distance, 1))
        etaText = eta.formatted(date: .omitted, time: .shortened)

        guard let next = upcoming() else {
            // Last leg: the destination itself.
            instruction = "Arrive at \(destinationName)"
            arrowSymbol = "mappin.circle"
            distanceText = Self.short(remaining)
            if remaining < 40 {
                arrived = true
                say("You've arrived at \(destinationName).")
                onCard?(true, card(), summary)
                Task {
                    try? await Task.sleep(for: .seconds(8))
                    stop(quietly: true)
                }
            } else {
                onCard?(true, remaining < 400 ? card() : nil, summary)
            }
            return
        }

        let index = steps.firstIndex(where: { $0 === next }) ?? stepIndex + 1
        let distance = location.distance(from: Self.endPoint(of: steps[index - 1].polyline))
        instruction = next.instructions
        arrowSymbol = Self.symbol(for: next.instructions)
        distanceText = Self.short(distance)

        // Speak twice: well ahead (scaled to speed) and at the turn.
        let speed = max(location.speed, 0)
        let far = max(400, speed * 30)
        let near = max(60, speed * 7)
        if distance < far && distance > near + 150 && spokenFar != index {
            spokenFar = index
            say("In \(Self.spoken(distance)), \(next.instructions)")
        }
        if distance <= near && spokenNear != index {
            spokenNear = index
            spokenFar = index
            say(next.instructions)
        }
        // The card shows from a little before the first prompt until the turn.
        onCard?(true, distance < max(600, speed * 40) ? card() : nil, summary)
    }

    private var summary: String {
        etaText.isEmpty ? "To \(destinationName)" : "To \(destinationName) · arrive \(etaText)"
    }

    private func card() -> NavCard {
        NavCard(arrow: Self.arrowImage(arrowSymbol), distance: distanceText, instruction: instruction,
                eta: etaText.isEmpty ? "" : "Arrive \(etaText)")
    }

    // MARK: speech

    private func say(_ text: String) {
        let text = text.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else { return }
        print("[nav] \(text)")
        if !audioBusy() {
            // Outside a conversation: a playback session of our own that ducks his music.
            let session = AVAudioSession.sharedInstance()
            try? session.setCategory(.playback, mode: .voicePrompt, options: [.duckOthers, .interruptSpokenAudioAndMixWithOthers])
            try? session.setActive(true)
            sessionMine = true
        }
        speech.speak(AVSpeechUtterance(string: text))
    }

    // MARK: geometry and formatting

    private static func endPoint(of line: MKPolyline) -> CLLocation {
        let p = line.points()[max(line.pointCount - 1, 0)].coordinate
        return CLLocation(latitude: p.latitude, longitude: p.longitude)
    }

    /// Metres from a fix to the nearest point of a polyline.
    private static func distance(from location: CLLocation, to line: MKPolyline) -> Double {
        let p = MKMapPoint(location.coordinate)
        let pts = line.points()
        guard line.pointCount > 1 else { return line.pointCount == 1 ? p.distance(to: pts[0]) : .infinity }
        var best = Double.infinity
        for i in 0..<(line.pointCount - 1) {
            let a = pts[i], b = pts[i + 1]
            let dx = b.x - a.x, dy = b.y - a.y
            let len = dx * dx + dy * dy
            let t = len == 0 ? 0 : max(0, min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len))
            best = min(best, p.distance(to: MKMapPoint(x: a.x + t * dx, y: a.y + t * dy)))
        }
        return best
    }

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

    static func short(_ metres: Double) -> String { shortFormatter.string(fromDistance: metres) }

    static func spoken(_ metres: Double) -> String {
        let miles = metres / 1609.34
        if miles >= 0.4 && miles < 0.6 { return "half a mile" }
        if miles >= 0.2 && miles < 0.3 { return "a quarter mile" }
        return fullFormatter.string(fromDistance: metres)
    }

    /// An SF Symbol for Apple Maps' instruction text ("Turn right onto Broad St", "Take exit 12").
    static func symbol(for instruction: String) -> String {
        let s = instruction.lowercased()
        if s.contains("u-turn") || s.contains("make a u") { return "arrow.uturn.left" }
        if s.contains("roundabout") || s.contains("traffic circle") { return "arrow.triangle.turn.up.right.circle" }
        if s.contains("merge") { return "arrow.merge" }
        if s.contains("exit") || s.contains("ramp") {
            return s.contains("left") ? "arrow.up.left" : "arrow.up.right"
        }
        if s.contains("slight left") || s.contains("bear left") || s.contains("keep left") { return "arrow.up.left" }
        if s.contains("slight right") || s.contains("bear right") || s.contains("keep right") { return "arrow.up.right" }
        if s.contains("left") { return "arrow.turn.up.left" }
        if s.contains("right") { return "arrow.turn.up.right" }
        if s.contains("arrive") || s.contains("destination") { return "mappin.circle" }
        return "arrow.up"
    }

    /// The symbol drawn white on clear, as a bitmap the glasses' display can take.
    static func arrowImage(_ symbol: String) -> UIImage? {
        let config = UIImage.SymbolConfiguration(pointSize: 72, weight: .bold)
        guard let glyph = UIImage(systemName: symbol, withConfiguration: config)?
            .withTintColor(.white, renderingMode: .alwaysOriginal) else { return nil }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = false
        return UIGraphicsImageRenderer(size: glyph.size, format: format).image { _ in glyph.draw(at: .zero) }
    }
}

extension Navigator: CLLocationManagerDelegate {
    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let last = locations.last, last.horizontalAccuracy >= 0, last.horizontalAccuracy < 65 else { return }
        Task { @MainActor in self.update(last) }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        print("[nav] location error: \(error)")
    }
}

extension Navigator: AVSpeechSynthesizerDelegate {
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in
            // Give his music its volume back, unless the conversation took the session over.
            guard self.sessionMine, !synthesizer.isSpeaking, !self.audioBusy() else { return }
            self.sessionMine = false
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }
}
