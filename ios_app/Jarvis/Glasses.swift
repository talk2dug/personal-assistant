import Foundation
import MWDATCamera
import MWDATCore
import MWDATDisplay
import MWDATInputs
import UIKit

// No SwiftUI in this file: the Display DSL's Text/Button/Image would clash with it.

/// The Meta Ray-Ban Display glasses, through Meta's Wearables Device Access Toolkit.
///
/// - Voice needs nothing from here: the glasses are a Bluetooth headset, so VoiceAudio's
///   playAndRecord session (with .allowBluetoothHFP) already hears and speaks through them.
/// - Display: a small card with Jarvis's state, what he heard and his last reply, plus a
///   Talk / Done button for the Neural Band.
/// - Camera: one photo per "look", from a camera stream started for it and stopped after.
///   The stream runs over a Wi-Fi network the glasses host, so the first photo takes a few
///   seconds (routes/live.py gives the glasses client a longer look timeout).
///
/// Developer Mode in the Meta AI app stands in for a Wearables Developer Center app
/// (Info.plist MWDAT MetaAppID "0").
@MainActor
final class Glasses: ObservableObject {
    @Published private(set) var registered = false
    @Published private(set) var status = "Not connected" {
        didSet { print("[glasses] \(status)") }
    }
    @Published private(set) var connected = false
    @Published private(set) var hasDisplay = false
    @Published var cameraAllowed = false

    /// The display's Talk / Done button.
    var onTalk: (() -> Void)?
    /// The display's End button while directions run.
    var onEndDirections: (() -> Void)?
    /// Swipe down while a video records (set only while one does).
    var onStopRecording: (() -> Void)?
    /// A faster-route offer's Take it / Keep buttons.
    var onTakeFaster: (() -> Void)?
    var onKeepRoute: (() -> Void)?

    private let wearables = Wearables.shared
    private var session: DeviceSession?
    private var sessionState: DeviceSessionState = .stopped
    private var display: Display?
    private var displayReady = false
    private var displayToken: AnyListenerToken?
    private var tasks: [Task<Void, Never>] = []
    private var keeper: Task<Void, Never>?
    private var connecting = false      // one search at a time: the keeper, a look and the button all call connect()
    private var lastCard: (state: String, heard: String, reply: String, talking: Bool)?
    private var sending = false
    private var resend = false

    static func configure() {
        do { try Wearables.configure() } catch { print("[glasses] configure failed: \(error)") }
    }

    init() {
        tasks.append(Task { [weak self] in
            guard let stream = self?.wearables.registrationStateStream() else { return }
            for await state in stream {
                guard let self else { return }
                self.registered = state == .registered
                if !self.registered && self.session != nil { self.disconnect() }
                // At launch the keeper's first try comes before Meta reports the registration, and
                // its next was 20 s away: the glasses kept showing last time's card, whose Talk
                // button no longer reached anything (2026-12-07). Connect as soon as it's known.
                if self.registered, self.keeper != nil, self.session == nil { Task { await self.connect() } }
                if !self.connected { self.status = self.registered ? "Registered. Tap Connect." : "Not registered" }
            }
        })
    }

    /// While glasses mode is on: reconnect whenever the session drops (glasses folded, asleep,
    /// out of range), checking every 20 s.
    func keepConnected(_ on: Bool) {
        keeper?.cancel()
        keeper = nil
        guard on else { disconnect(); return }
        keeper = Task { [weak self] in
            var tries = 0
            while !Task.isCancelled {
                if let self, self.registered, self.session == nil { await self.connect() }
                tries += 1
                // Quickly at first (just launched, glasses just unfolded), then every 20 s.
                try? await Task.sleep(for: .seconds(tries < 10 ? 3 : 20))
                if let self, self.session != nil { tries = 0 }
            }
        }
    }

    // MARK: registration (opens the Meta AI app, which calls back on jarvisapp://)

    func register() async {
        do {
            try await wearables.startRegistration()
        } catch {
            status = "Registration failed: \(error.localizedDescription)"
        }
    }

    static func handle(url: URL) {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.queryItems?.contains(where: { $0.name == "metaWearablesAction" }) == true else { return }
        Task {
            do { _ = try await Wearables.shared.handleUrl(url) } catch { print("[glasses] handleUrl: \(error)") }
        }
    }

    /// Camera permission goes through Meta AI, so ask once up front, never mid-conversation.
    func allowCamera() async {
        do {
            var status = try await wearables.checkPermissionStatus(.camera)
            if status != .granted { status = try await wearables.requestPermission(.camera) }
            cameraAllowed = status == .granted
        } catch {
            self.status = "Camera permission: \(error.localizedDescription)"
        }
    }

    // MARK: session

    func connect() async {
        guard registered else { status = "Register with Meta AI first"; return }
        guard session == nil, !connecting else { return }
        connecting = true
        defer { connecting = false }
        status = "Looking for your glasses…"
        let selector = AutoDeviceSelector(wearables: wearables)
        // The selector fills in from the device list; give it a moment before creating the session.
        for _ in 0..<20 where selector.activeDevice == nil {
            try? await Task.sleep(for: .milliseconds(500))
        }
        guard let deviceId = selector.activeDevice else {
            status = "No glasses found. Are they on and connected in Meta AI?"
            return
        }
        do {
            let session = try wearables.createSession(deviceSelector: selector)
            self.session = session
            let states = session.stateStream()
            let errors = session.errorStream()
            tasks.append(Task { [weak self] in
                for await state in states {
                    guard let self else { return }
                    let was = self.sessionState
                    self.sessionState = state
                    print("[glasses] session \(state)")
                    if state == .stopped { self.sessionEnded() }
                    if state == .paused {
                        self.paused = true
                        self.status = "Stepped aside: the glasses' own buttons are free. Tap the touchpad to bring Jarvis back."
                    }
                    if state == .started && was == .paused { self.resumed() }
                }
            })
            tasks.append(Task { [weak self] in
                for await error in errors {
                    print("[glasses] session error: \(error)")
                    self?.status = error.localizedDescription
                }
            })
            try session.start()
            for _ in 0..<30 where sessionState != .started {
                try? await Task.sleep(for: .milliseconds(500))
            }
            guard sessionState == .started else {
                status = "The glasses didn't start a session."
                disconnect()
                return
            }
            connected = true
            cameraAllowed = (try? await wearables.checkPermissionStatus(.camera)) == .granted
            hasDisplay = wearables.deviceForIdentifier(deviceId)?.supportsDisplay() ?? false
            status = hasDisplay ? "Connected" : "Connected (no display on these glasses)"
            if hasDisplay { startDisplay(on: session) }
            startGestures(on: session)
        } catch DeviceSessionError.datAppOnTheGlassesUpdateRequired {
            status = "The glasses need an app update. Opening Meta AI…"
            try? await wearables.openDATGlassesAppUpdate()
            disconnect()
        } catch {
            status = "Couldn't connect: \(error.localizedDescription)"
            disconnect()
        }
    }

    // MARK: stepping aside (the glasses' own capture works only while Jarvis's session is paused)

    @Published private(set) var paused = false

    /// Swipe down (or the phone): clear Jarvis's screen and pause the session, so the glasses'
    /// capture button and the rest of their own features work. A touchpad tap resumes.
    func stepAside() {
        guard let session, sessionState == .started else { return }
        Task {
            if displayReady { try? await display?.clearDisplay() }
            session.pause()
        }
    }

    func bringBack() {
        guard let session, sessionState == .paused else { return }
        session.resume()
    }

    /// Inputs (beta) may not come back from a pause on their own (Meta known issue): start them again.
    private func resumed() {
        paused = false
        status = hasDisplay ? "Connected" : "Connected (no display on these glasses)"
        guard let session else { return }
        gestureTask?.cancel()
        try? session.removeInputs()
        startGestures(on: session)
        render()
    }

    func disconnect() {
        display?.stop()
        session?.stop()
        sessionEnded()
    }

    // MARK: gestures (Neural Band, MWDATInputs: experimental)

    private var gestureTask: Task<Void, Never>?
    private var gestureErrorToken: AnyListenerToken?
    @Published private(set) var gestures = "Off"

    /// Thumb swipe up on the Neural Band = Talk / Done, from anywhere, no button needed. A pinch
    /// is left to the display's own buttons (the highlighted one, Talk by default). Meta may
    /// want Inputs approved for the app in its developer center; if so this fails and the
    /// display buttons are the way in.
    private func startGestures(on session: DeviceSession) {
        do {
            // Only the Neural Band. The default also claims the capture and action buttons (the
            // glasses' own photo/video button stopped working), and the touchpad: its one-finger
            // tap is the system's pause/resume, which then came to Jarvis as a select instead.
            let config = InputsConfiguration(sources: [.neuralBand], consumeBack: false)
            guard let inputs = try session.addInputs(configuration: config) else {
                gestures = "Unavailable"
                return
            }
            gestures = "Swipe up to talk"
            gestureErrorToken = inputs.errorPublisher.listen { [weak self] error in
                print("[glasses] gestures error: \(error)")
                Task { @MainActor in self?.gestures = "Not allowed (\(error.localizedDescription))" }
            }
            let events = inputs.events
            gestureTask?.cancel()
            gestureTask = Task { [weak self] in
                for await event in events {
                    if case .drag = event { continue }      // every twitch of the finger; too chatty to log
                    print("[glasses] input: \(event)")
                    if case .nav(let direction, let source, _) = event, source == .neuralBand || source == .captouch {
                        // Presenting: every swipe is the teleprompter's (up mustn't start Jarvis talking).
                        if self?.prompter != nil { self?.onPrompterSwipe?(direction) }
                        else if direction == .down, let stop = self?.onStopRecording { stop() }
                        else if direction == .up { self?.talkPressed() }
                        // Swipe down used to step Jarvis aside (pause the session). It never freed
                        // the glasses' capture button, and an accidental one left Jarvis paused.
                    }
                    // A pinch. With the Neural Band claimed, the display's buttons never get it
                    // (2026-12-07 log: eight pinches on Talk, no click), so it's Talk / Done here.
                    if case .select(let source, _) = event, source == .neuralBand, let self, self.prompter == nil {
                        // The faster-route card's highlighted button is "Take it".
                        if self.navigating, self.navCard == nil, self.offerText != nil { self.onTakeFaster?() }
                        else { self.talkPressed() }
                    }
                }
            }
        } catch {
            gestures = "Not allowed (\(error.localizedDescription))"
            print("[glasses] gestures: \(error)")
        }
    }

    private var lastTalk = Date.distantPast

    /// Talk / Done from a pinch, a swipe up or the display's button: whichever comes first, once.
    func talkPressed() {
        guard Date().timeIntervalSince(lastTalk) > 0.8 else { return }
        lastTalk = Date()
        onTalk?()
    }

    private func sessionEnded() {
        gestureTask?.cancel()
        gestureTask = nil
        gestureErrorToken = nil
        gestures = "Off"
        displayToken = nil
        display = nil
        displayReady = false
        session = nil
        paused = false
        connected = false
        hasDisplay = false
        status = registered ? "Disconnected" : "Not registered"
    }

    // MARK: display

    private func startDisplay(on session: DeviceSession) {
        do {
            let display = try session.addDisplay()
            self.display = display
            displayToken = display.statePublisher.listen { [weak self] state in
                Task { @MainActor in
                    guard let self else { return }
                    self.displayReady = state == .started
                    if self.displayReady { self.render() }
                }
            }
            display.start()
        } catch {
            status = "Display: \(error.localizedDescription)"
        }
    }

    /// What the glasses show. Each call replaces the card; sends are coalesced so a fast
    /// stream of reply chunks doesn't queue up dozens of Bluetooth sends.
    func show(state: String, heard: String, reply: String, talking: Bool) {
        lastCard = (state, heard, reply, talking)
        render()
    }

    // MARK: teleprompter (Teleprompter.swift)

    struct PrompterCard: Equatable {
        let title: String
        let body: String
        let position: String
    }

    /// Swipes while presenting (right / left / down); nothing else reaches Jarvis meanwhile.
    var onPrompterSwipe: ((NavDirection) -> Void)?
    private var prompter: PrompterCard?
    private var prompterKeepAwake: Task<Void, Never>?
    private var prompterTick = false

    /// Show a page of notes (nil ends presenting). While a page is up it's sent again every 12 s:
    /// the display dims at 20 s and sleeps at 25 s without a new screen.
    func showPrompter(_ card: PrompterCard?) {
        prompter = card
        if card == nil {
            prompterKeepAwake?.cancel()
            prompterKeepAwake = nil
        } else if prompterKeepAwake == nil {
            prompterKeepAwake = Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(12))
                    guard !Task.isCancelled, let self, self.prompter != nil else { return }
                    self.prompterTick.toggle()      // a changed screen, in case an identical one is ignored
                    self.render()
                }
            }
        }
        render()
    }

    private func prompterCard(_ card: PrompterCard) -> FlexBox {
        FlexBox(direction: .column, spacing: 10) {
            Text(Self.clip(card.title, 48), style: .heading)
            Text(card.body, style: .body)
            Text(card.position + (prompterTick ? " " : ""), style: .meta, color: .secondary)
        }
    }

    // MARK: navigation (Navigation.swift)

    /// While directions run: the next turn when it's near, nothing otherwise.
    private var navigating = false
    private var navCard: NavCard?
    private var navSummary = ""
    private var offerText: String?

    func showOffer(_ text: String?) {
        offerText = text
        render()
    }

    func showNavigation(active: Bool, card: NavCard?, summary: String) {
        navigating = active
        navCard = card
        navSummary = summary
        render()
    }

    private func render() {
        guard displayReady, let display else { return }
        if sending { resend = true; return }
        sending = true
        let card = lastCard ?? (state: "idle", heard: "", reply: "", talking: false)
        let view: FlexBox?
        if let prompter {
            view = prompterCard(prompter)
        } else if let nav = navCard {
            view = turnCard(nav, talking: card.talking)
        } else if navigating, let offer = offerText {
            view = offerCard(offer)
        } else if navigating && !card.talking {
            // Between turns: one quiet line, and the buttons he needs (2026-11-29: with a blank
            // display there was nothing to press to talk to Jarvis or end the directions).
            view = navStrip()
        } else {
            view = conversationCard(card)
        }
        Task {
            do {
                if let view { try await display.send(view) } else { try await display.clearDisplay() }
            } catch {
                print("[glasses] display send: \(error)")
            }
            sending = false
            if resend { resend = false; render() }
        }
    }

    private func conversationCard(_ card: (state: String, heard: String, reply: String, talking: Bool)) -> FlexBox {
        let talk = { [weak self] in self?.talkPressed() }
        return FlexBox(direction: .column, spacing: 8) {
            Text("Jarvis · \(Self.label(card.state))", style: .heading)
            if !card.heard.isEmpty {
                Text(Self.clip(card.heard, 90), style: .meta, color: .secondary)
            }
            if !card.reply.isEmpty {
                Text(Self.clip(card.reply, 240), style: .body)
            }
            ButtonGroup {
                Button(label: card.talking ? "Done" : "Talk", style: .primary,
                       iconName: card.talking ? .checkmark : nil,
                       onClick: { Task { @MainActor in talk() } })
                    .actionRole(.primary)
            }
        }
        .padding(20)
        .background(.card)
    }

    /// Talk (or Done while talking) and End: on every directions view, so he can always reach
    /// Jarvis or stop the route from the Neural Band.
    private func navButtons(talking: Bool) -> ButtonGroup {
        let talk = { [weak self] in self?.talkPressed() }, onEnd = self.onEndDirections
        return ButtonGroup {
            Button(label: talking ? "Done" : "Talk", style: .primary,
                   iconName: talking ? .checkmark : nil,
                   onClick: { Task { @MainActor in talk() } })
                .actionRole(.primary)
            Button(label: "End", style: .secondary, iconName: nil,
                   onClick: { Task { @MainActor in onEnd?() } })
        }
    }

    /// Glanceable: the arrow, how far, onto what. Nothing to read twice.
    private func turnCard(_ nav: NavCard, talking: Bool) -> FlexBox {
        if let graphic = nav.graphic {
            // The drawn card (NavGraphics.swift): exit sign, shields, arrow, countdown.
            return FlexBox(direction: .column, spacing: 8) {
                Image(image: graphic, sizePreset: .fill)
                navButtons(talking: talking)
            }
            .padding(8)
        }
        return FlexBox(direction: .column, spacing: 10) {
            FlexBox(direction: .row, spacing: 16, crossAlignment: .center) {
                if let arrow = nav.arrow {
                    Image(image: arrow, sizePreset: .icon)
                }
                FlexBox(direction: .column, spacing: 4) {
                    Text(nav.distance, style: .heading)
                    Text(Self.clip(nav.instruction, 60), style: .body)
                    if !nav.eta.isEmpty {
                        Text(nav.eta, style: .meta, color: .secondary)
                    }
                }
                .flexShrink(1)
            }
            navButtons(talking: talking)
        }
        .padding(20)
        .background(.card)
    }

    private func offerCard(_ text: String) -> FlexBox {
        let take = onTakeFaster, keep = onKeepRoute
        return FlexBox(direction: .column, spacing: 8) {
            Text("Faster route", style: .heading)
            Text(Self.clip(text, 60), style: .body)
            ButtonGroup {
                Button(label: "Take it", style: .primary, iconName: .checkmark,
                       onClick: { Task { @MainActor in take?() } })
                    .actionRole(.primary)
                Button(label: "Keep", style: .secondary, iconName: nil,
                       onClick: { Task { @MainActor in keep?() } })
            }
        }
        .padding(18)
        .background(.card)
    }

    private func navStrip() -> FlexBox {
        FlexBox(direction: .column, spacing: 8) {
            Text(Self.clip(navSummary, 50), style: .meta, color: .secondary)
            navButtons(talking: false)
        }
        .padding(14)
        .background(.card)
    }

    private static func label(_ state: String) -> String {
        switch state {
        case "listening": return "listening"
        case "thinking": return "thinking…"
        case "speaking": return "speaking"
        default: return "ready"
        }
    }

    private static func clip(_ text: String, _ n: Int) -> String {
        text.count <= n ? text : "…" + text.suffix(n - 1)
    }

    // MARK: camera

    /// One JPEG from the glasses' camera, or nil. Starts a stream for it and stops it after.
    /// The glasses' camera for a look, a photo or a recording: connects if needed and checks the
    /// permission. nil (with the reason in `status` or the log) when it can't be had.
    func camera(_ config: StreamConfiguration) async -> Camera? {
        if session == nil { await connect() }        // asleep or dropped since: try once now
        if sessionState == .paused { bringBack(); try? await Task.sleep(for: .seconds(1)) }
        guard let session, sessionState == .started else {
            print("[glasses] camera: no session (\(sessionState))")
            return nil
        }
        if !cameraAllowed {
            cameraAllowed = (try? await wearables.checkPermissionStatus(.camera)) == .granted
        }
        guard cameraAllowed else {
            status = "Camera not allowed. Tap Allow the glasses' camera in Settings."
            return nil
        }
        do {
            return try session.addCamera(config: config)
        } catch {
            print("[glasses] addCamera: \(error)")
            return nil
        }
    }

    func capturePhoto() async -> Data? {
        print("[glasses] look: starting the camera")
        guard let camera = await camera(StreamConfiguration(videoCodec: .raw, resolution: .medium, frameRate: 15))
        else { return nil }
        let stream = camera.stream
        let tokens = ListenerTokenBag()
        let box = PhotoBox()
        let data: Data? = await withCheckedContinuation { continuation in
            box.continuation = continuation
            stream.photoDataPublisher.listen { photo in
                Task { @MainActor in box.finish(photo.data) }
            }.store(in: tokens)
            // The still photo can fail on the glasses (photoCaptureFailed); a frame from the video
            // stream is the fallback, so keep the latest one.
            stream.videoFramePublisher.listen { frame in
                Task { @MainActor in box.frame(frame) }
            }.store(in: tokens)
            stream.errorPublisher.listen { error in
                print("[glasses] stream error: \(error)")
                Task { @MainActor in box.photoFailed() }
            }.store(in: tokens)
            stream.statePublisher.listen { state in
                Task { @MainActor in
                    guard state == .streaming, !box.asked else { return }
                    box.asked = true
                    if !stream.capturePhoto(format: .jpeg) {
                        try? await Task.sleep(for: .milliseconds(500))
                        if !stream.capturePhoto(format: .jpeg) { box.photoFailed() }
                    }
                }
            }.store(in: tokens)
            stream.start()
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(14))
                box.finish(nil)
            }
        }
        tokens.clear()
        camera.stop()
        print("[glasses] look: \(data.map { "\($0.count)-byte photo" } ?? "no photo")")
        guard let data, let image = UIImage(data: data) else { return nil }
        return CameraGrabber.shrink(image)
    }
}

@MainActor
final class PhotoBox {
    var continuation: CheckedContinuation<Data?, Never>?
    var asked = false
    private var latest: VideoFrame?
    private var wantFrame = false

    func finish(_ data: Data?) {
        continuation?.resume(returning: data)
        continuation = nil
    }

    func frame(_ frame: VideoFrame) {
        latest = frame
        if wantFrame { useFrame() }
    }

    /// The still photo failed: send the latest video frame, or the next one to arrive (the
    /// 14 s timeout still ends the wait if none ever does).
    func photoFailed() {
        guard continuation != nil else { return }
        wantFrame = true
        if latest != nil { useFrame() }
    }

    private func useFrame() {
        guard let latest, let jpeg = latest.makeUIImage()?.jpegData(compressionQuality: 0.85) else { return }
        print("[glasses] look: using a video frame instead of a photo")
        wantFrame = false
        finish(jpeg)
    }
}
