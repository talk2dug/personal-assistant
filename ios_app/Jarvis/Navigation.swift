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
    /// The whole card drawn as a picture: exit sign, shields, arrow, countdown (NavGraphics.swift).
    var graphic: UIImage? = nil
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
    /// The turn card as drawn for the glasses, shown on the Drive tab too.
    @Published private(set) var cardImage: UIImage?
    @Published private(set) var status = ""
    @Published private(set) var places: [SavedPlace] = []
    /// A faster route Apple Maps found in traffic, waiting for his yes ("Take it").
    @Published private(set) var offer: FasterRoute?

    /// The glasses: (directions running, the turn card or nil, a one-line summary).
    var onCard: ((Bool, NavCard?, String) -> Void)?
    /// True while the live conversation owns the audio session (VoiceAudio).
    var audioBusy: () -> Bool = { false }
    /// The glasses: a faster-route offer to show with Take it / Keep, or nil to clear it.
    var onOffer: ((String?) -> Void)?

    private let manager = CLLocationManager()
    private let speech = AVSpeechSynthesizer()
    private var destination: MKMapItem?
    /// The turn-by-turn decisions for the current route (Guidance.swift).
    private var guidance: Guidance?
    private var lastReroute = Date.distantPast
    private var lastLocation: CLLocation?
    private var arrived = false
    private var sessionMine = false
    private var trafficTask: Task<Void, Never>?
    private var nearTurn = false
    /// After "Keep": stay quiet unless something saves this much more than what he turned down.
    private var declinedSaving: TimeInterval?
    private var declinedAt = Date.distantPast
    // The countdown bar: how far off the turn was when its card first showed.
    private var cardStep: Int?
    private var cardFrom: Double = 0
    private var lastScene: NavScene?
    private var lastSentCard = false
    private var lastSummary = ""
    /// This drive's record (DriveLog.swift).
    private var log: DriveLog?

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
        log = DriveLog(destination: destinationName, from: here)
        guard await calculate(from: here) else {
            log?.finish()
            log = nil
            return
        }
        active = true
        status = ""
        startTrafficChecks()
        let first = guidance?.firstInstruction ?? ""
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
        trafficTask?.cancel()
        trafficTask = nil
        clearOffer()
        declinedSaving = nil
        manager.stopUpdatingLocation()
        manager.allowsBackgroundLocationUpdates = false
        active = false
        route = nil
        destination = nil
        instruction = ""
        distanceText = ""
        etaText = ""
        status = ""
        cardImage = nil
        cardStep = nil
        lastScene = nil
        lastSentCard = false
        lastSummary = ""
        onCard?(false, nil, "")
        if wasActive && !quietly { say("Directions off.") }
        log?.finish()
        log = nil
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
            guidance = Guidance(route)
            log?.route(route, why: active ? "reroute" : "start")
            arrived = false
            return true
        } catch {
            fail("I couldn't get directions: \(error.localizedDescription)")
            return false
        }
    }

    // MARK: following the route (the decisions are in Guidance.swift)

    private func update(_ location: CLLocation) {
        lastLocation = location
        guard active, var guidance, !arrived else { return }
        let result = guidance.update(MKMapPoint(location.coordinate), speed: location.speed)
        self.guidance = guidance
        log?.fix(location, result, progress: guidance.progress)
        switch result.state {
        case .offRoute:
            return
        case .reroute:
            guard Date().timeIntervalSince(lastReroute) > 20 else { return }
            lastReroute = Date()
            say("Rerouting.")
            Task { if await calculate(from: location) { update(location) } }
            return
        case .arrived:
            arrived = true
            instruction = "Arrive at \(destinationName)"
            arrowSymbol = "mappin.circle"
            distanceText = Guidance.short(0)
            say("You've arrived at \(destinationName).")
            var scene = NavScene.parse("Arrive at the destination")
            scene.progress = 1
            scene.road = destinationName
            cardImage = Self.draw(scene)
            onCard?(true, card(), summary)
            Task {
                try? await Task.sleep(for: .seconds(8))
                stop(quietly: true)
            }
            return
        case .following:
            break
        }
        if let route {
            etaText = Date().addingTimeInterval(route.expectedTravelTime * result.remaining / max(guidance.track.total, 1))
                .formatted(date: .omitted, time: .shortened)
        }
        if let step = result.nextStep {
            instruction = guidance.instructions[step]
            arrowSymbol = Self.symbol(for: instruction)
        } else {
            instruction = "Arrive at \(destinationName)"
            arrowSymbol = "mappin.circle"
        }
        distanceText = Guidance.short(result.toTurn)
        if let line = result.say { say(line) }
        nearTurn = result.showCard
        guard result.showCard else {
            cardImage = nil
            cardStep = nil
            lastScene = nil
            if lastSentCard || summary != lastSummary { onCard?(true, nil, summary) }
            lastSentCard = false
            lastSummary = summary
            return
        }
        // Redraw only when what's on it changes: the distance steps every 50-500 ft, the bar in 5% steps.
        let scene = self.scene(for: result, guidance: guidance)
        if scene != lastScene || !lastSentCard {
            lastScene = scene
            cardImage = Self.draw(scene)
            onCard?(true, card(), summary)
            lastSentCard = true
            lastSummary = summary
        }
    }

    // MARK: faster routes in traffic
    //
    // What he'd use Waze for (2026-11-29): Waze has no public API, but Apple Maps' routes are
    // traffic-aware. Every few minutes, ask again from where he is, find which answer is the
    // road he's already on (today's traffic time for it), and offer an alternative that saves
    // at least 5 minutes. Never near a turn; an unanswered offer lapses.

    struct FasterRoute {
        let route: MKRoute
        let saves: TimeInterval
        var minutes: Int { Int((saves / 60).rounded()) }
        var via: String { route.name.isEmpty ? "" : " via \(route.name)" }
    }

    static let checkEvery: Duration = .seconds(180)
    static let minimumSaving: TimeInterval = 300

    private func startTrafficChecks() {
        trafficTask?.cancel()
        trafficTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: Navigator.checkEvery)
                guard let self, !Task.isCancelled, self.active else { return }
                await self.checkTraffic()
            }
        }
    }

    func checkTraffic() async {
        guard active, !arrived, !nearTurn, offer == nil, let destination, let guidance,
              let driven = guidance.progress else { return }
        let request = MKDirections.Request()
        request.source = MKMapItem.forCurrentLocation()
        request.destination = destination
        request.transportType = .automobile
        request.requestsAlternateRoutes = true
        guard let routes = try? await MKDirections(request: request).calculate().routes, !routes.isEmpty else { return }

        // The road still ahead of him on his current route, every ~200 m.
        let track = guidance.track
        let samples = stride(from: driven, to: track.total, by: 200).map { track.point(at: $0) }
        guard samples.count >= 3 else { return }        // nearly there: not worth a change
        var current: TimeInterval?
        var others: [MKRoute] = []
        for candidate in routes {
            // His own road scores 100% (the samples come from its geometry); a real alternative
            // can share most of it (I-64 vs the Turnpike from the airport: 85%), so the bar is high.
            if Self.overlap(samples, candidate.polyline) >= 0.95 {
                current = min(current ?? .infinity, candidate.expectedTravelTime)
            } else {
                others.append(candidate)
            }
        }
        // Without today's time for his own road, compare with the original estimate, and ask for more.
        let baseline = current ?? (route.map { $0.expectedTravelTime * (track.total - driven) / max(track.total, 1) } ?? 0)
        let needed = current == nil ? Self.minimumSaving + 180 : Self.minimumSaving
        guard let best = others.min(by: { $0.expectedTravelTime < $1.expectedTravelTime }) else { return }
        let saves = baseline - best.expectedTravelTime
        guard saves >= needed, saves >= baseline * 0.1 else { return }
        if let declined = declinedSaving, Date().timeIntervalSince(declinedAt) < 900, saves < declined + 180 { return }

        let found = FasterRoute(route: best, saves: saves)
        offer = found
        print("[nav] faster route\(found.via): saves \(found.minutes) min")
        say("Traffic ahead. There's a faster route\(found.via) that saves \(found.minutes) minutes. Take it?")
        onOffer?("Saves \(found.minutes) min\(found.via)")
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(90))
            if let self, self.offer?.route === found.route { self.clearOffer() }
        }
    }

    /// "Take it": switch to the offered route.
    func takeFaster() {
        guard let found = offer else { return }
        clearOffer()
        route = found.route
        guidance = Guidance(found.route)
        log?.route(found.route, why: "faster")
        say("Switched. That saves about \(found.minutes) minutes.")
        if let here = lastLocation { update(here) }
    }

    /// "Keep my route".
    func keepRoute() {
        guard let found = offer else { return }
        declinedSaving = found.saves
        declinedAt = Date()
        clearOffer()
        say("Okay, staying on this route.")
    }

    private func clearOffer() {
        guard offer != nil else { return }
        offer = nil
        onOffer?(nil)
    }

    /// The share of `samples` lying on `line` (within 50 m).
    private static func overlap(_ samples: [MKMapPoint], _ line: MKPolyline) -> Double {
        let other = Track(steps: [(line, "")])
        let on = samples.filter { (other.project($0, from: 0, to: other.total)?.off ?? .infinity) < 50 }
        return Double(on.count) / Double(max(samples.count, 1))
    }

    private var summary: String {
        etaText.isEmpty ? "To \(destinationName)" : "To \(destinationName) · arrive \(etaText)"
    }

    private func card() -> NavCard {
        NavCard(arrow: Self.arrowImage(arrowSymbol), graphic: cardImage, distance: distanceText, instruction: instruction,
                eta: etaText.isEmpty ? "" : "Arrive \(etaText)")
    }

    /// What the card shows for this fix.
    private func scene(for result: GuidanceUpdate, guidance: Guidance) -> NavScene {
        var scene = NavScene.parse(result.nextStep.map { guidance.instructions[$0] } ?? "Arrive at the destination")
        if result.nextStep == nil { scene.road = destinationName }
        scene.distance = distanceText
        if cardStep != result.nextStep || cardStep == nil {
            cardStep = result.nextStep
            cardFrom = max(result.toTurn, 1)
        }
        scene.progress = (max(0, min(1, 1 - result.toTurn / cardFrom)) * 20).rounded() / 20
        if let step = result.nextStep, let then = guidance.followedClosely(step) {
            scene.then = NavScene.parse(guidance.instructions[then.step]).maneuver
        }
        scene.eta = etaText.isEmpty ? "" : "Arrive \(etaText)"
        return scene
    }

    static func draw(_ scene: NavScene) -> UIImage? {
        NavGraphics.render(scene).map { UIImage(cgImage: $0) }
    }

    // MARK: speech

    private func say(_ text: String) {
        let text = text.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else { return }
        print("[nav] \(text)")
        log?.say(text)
        if !audioBusy() {
            // Outside a conversation: a playback session of our own that ducks his music.
            let session = AVAudioSession.sharedInstance()
            try? session.setCategory(.playback, mode: .voicePrompt, options: [.duckOthers, .interruptSpokenAudioAndMixWithOthers])
            try? session.setActive(true)
            sessionMine = true
        }
        speech.speak(AVSpeechUtterance(string: Guidance.speakable(text)))
    }

    // MARK: the glasses' arrow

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
