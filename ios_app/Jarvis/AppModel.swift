import AVFoundation
import SwiftUI

struct ChatItem: Identifiable, Equatable {
    enum Who { case me, jarvis, note }
    let id = UUID()
    let who: Who
    var text: String
}

/// A card Jarvis put up with show_content (core/ui_content.py).
struct Card: Identifiable {
    let id = UUID()
    let kind: String
    let title: String
    let body: String
    let doc: String?
    let pages: Int
    let page: Int

    init(_ json: [String: Any]) {
        kind = json["kind"] as? String ?? "text"
        doc = json["doc"] as? String
        pages = json["pages"] as? Int ?? 0
        page = json["page"] as? Int ?? 0
        switch kind {
        case "model":
            title = json["name"] as? String ?? "3D model"
            body = "Open it in the headset to see the model."
        case "review_item":
            title = "Review item"
            body = "Item #\(json["review_item_id"] as? Int ?? 0) is waiting in the review queue."
        default:
            title = json["title"] as? String ?? ""
            body = json["body"] as? String ?? ""
        }
    }
}

@MainActor
final class AppModel: ObservableObject {
    enum Phase: Equatable {
        case unpaired
        case pairing(code: String)
        case connecting
        case ready
        case failed(String)
    }

    @Published var phase: Phase = .unpaired
    /// The live session's state: idle | listening | thinking | speaking.
    @Published var state = "idle"
    @Published var hearing = false
    @Published var items: [ChatItem] = []
    @Published var card: Card?
    @Published var speakReplies = Settings.speakReplies {
        didSet { Settings.speakReplies = speakReplies }
    }

    /// Glasses mode: Jarvis answers for the glasses, the display mirrors the conversation, and
    /// "look" uses the glasses' camera. Voice goes through them on its own (Bluetooth headset).
    @Published var glassesMode = UserDefaults.standard.bool(forKey: "glassesMode") {
        didSet {
            UserDefaults.standard.set(glassesMode, forKey: "glassesMode")
            glasses.keepConnected(glassesMode)
            if Settings.token != nil { connect() }      // the brain's wording follows the mode
        }
    }
    let glasses = Glasses()
    let navigator = Navigator()

    /// Which surface this is, so the brain answers for it (routes/live.py _VIEWING).
    var client: String { glassesMode ? "glasses" : "iphone" }
    private var lastHeard = ""

    private let link = LiveLink()
    private let audio = VoiceAudio()
    private let camera = CameraGrabber()
    private var jarvisTurn: Int?          // index of the reply being streamed into
    private var typed: [String] = []      // typed turns already shown, so "heard" doesn't repeat them
    private var hasConnected = false
    private var retryDelay: TimeInterval = 1
    private var retryTask: Task<Void, Never>?
    private var pairingTask: Task<Void, Never>?

    var inConversation: Bool { state != "idle" }

    init() {
        link.onEvent = { [weak self] event in
            MainActor.assumeIsolated { self?.handle(event) }
        }
        audio.onPCM = { [weak link] pcm in link?.send(audio: pcm) }
        glasses.onTalk = { [weak self] in self?.toggleConversation() }
        navigator.onCard = { [weak self] active, card, summary in
            self?.glasses.showNavigation(active: active, card: card, summary: summary)
        }
        glasses.onEndDirections = { [weak self] in self?.navigator.stop() }
        navigator.onOffer = { [weak self] text in self?.glasses.showOffer(text) }
        glasses.onTakeFaster = { [weak self] in self?.navigator.takeFaster() }
        glasses.onKeepRoute = { [weak self] in self?.navigator.keepRoute() }
        navigator.audioBusy = { [weak self] in self?.audio.isRunning ?? false }
        PushDelegate.onOpen = { [weak self] body in self?.note("🔔 \(body)") }
        if Settings.token != nil { connect() }
        glasses.keepConnected(glassesMode)
    }

    // MARK: pairing

    func pair() {
        pairingTask?.cancel()
        pairingTask = Task {
            do {
                let request = try await Pairing.request(name: "Jarvis iPhone")
                phase = .pairing(code: request.code)
                let deadline = Date().addingTimeInterval(TimeInterval(request.expires_in))
                while !Task.isCancelled && Date() < deadline {
                    try await Task.sleep(for: .seconds(2))
                    let result = try await Pairing.poll(request)
                    switch result.status {
                    case "approved":
                        Settings.token = result.token
                        connect()
                        return
                    case "pending":
                        continue
                    default:
                        phase = .failed("Pairing \(result.status). Try again.")
                        return
                    }
                }
                if !Task.isCancelled { phase = .failed("The code expired. Try again.") }
            } catch is CancellationError {
            } catch {
                phase = .failed(error.localizedDescription)
            }
        }
    }

    func unpair() {
        link.disconnect()
        audio.stop()
        Settings.token = nil
        state = "idle"
        hasConnected = false
        phase = .unpaired
    }

    // MARK: connection

    func connect() {
        retryTask?.cancel()
        guard Settings.token != nil else { phase = .unpaired; return }
        if phase != .ready { phase = .connecting }
        link.connect(client: client)
    }

    /// Back in the foreground: reconnect if the socket went away while suspended.
    func resume() {
        if Settings.token != nil && !link.isOpen { connect() }
    }

    private func scheduleRetry() {
        retryTask?.cancel()
        let delay = retryDelay
        retryDelay = min(retryDelay * 2, 30)
        retryTask = Task {
            try? await Task.sleep(for: .seconds(delay))
            if !Task.isCancelled { connect() }
        }
    }

    // MARK: talking

    func toggleConversation() {
        inConversation ? endConversation() : startConversation()
    }

    func startConversation() {
        Task {
            guard await AVAudioApplication.requestRecordPermission() else {
                note("Jarvis needs the microphone. Turn it on in Settings > Jarvis.")
                return
            }
            do {
                try audio.start()
            } catch {
                note("The microphone wouldn't start: \(error.localizedDescription)")
                return
            }
            audio.sending = true
            link.send(["type": "start"])
        }
    }

    func endConversation() {
        audio.sending = false
        link.send(["type": "end"])
    }

    func send(text: String) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        items.append(ChatItem(who: .me, text: text))
        typed.append(text)
        jarvisTurn = nil
        link.send(["type": "text", "text": text])
    }

    // MARK: events

    private func handle(_ event: LiveLink.Event) {
        switch event {
        case .open:
            phase = .ready
            Task { await setUpPush() }      // every connection: the server may be new since
            hasConnected = true
            retryDelay = 1
        case .closed(let code, let reason):
            audio.sending = false
            state = "idle"
            hearing = false
            switch code {
            case 4401:
                Settings.token = nil
                phase = .unpaired
                note("Jarvis no longer recognises this phone. Pair it again.")
            case 4503:
                phase = .failed("Jarvis's speech-to-text isn't running on the server.")
            default:
                // Once it has worked, a drop just reconnects behind the chat; a first
                // connection that fails says why.
                phase = hasConnected ? .connecting : .failed(reason.isEmpty ? "Can't reach Jarvis." : reason)
                scheduleRetry()
            }
        case .say(let seq, let text, let wav):
            print("[live] say seq=\(seq) wav=\(wav?.count ?? -1) speak=\(speakReplies) text=\(text.prefix(40))")
            if !text.isEmpty {
                if let i = jarvisTurn, items.indices.contains(i) {
                    items[i].text += " " + text
                } else {
                    items.append(ChatItem(who: .jarvis, text: text))
                    jarvisTurn = items.count - 1
                }
            }
            mirror()
            if let wav, speakReplies {
                audio.play(wav: wav) { [weak self] in self?.link.send(["type": "played", "seq": seq]) }
            } else {
                link.send(["type": "played", "seq": seq])
            }
        case .message(let json):
            message(json)
        }
    }

    private func message(_ json: [String: Any]) {
        print("[live] \(json["type"] ?? "?") \(json["type"] as? String == "ready" ? json : [:])")
        if json["type"] as? String == "ready", json["voice"] as? Bool == false {
            note("Jarvis's voice is off on the server, so replies come as text only.")
        }
        switch json["type"] as? String {
        case "state":
            state = json["state"] as? String ?? "idle"
            if state != "listening" { hearing = false }
            if state == "idle" { audio.sending = false }
            mirror()
        case "hearing":
            hearing = true
        case "heard":
            hearing = false
            jarvisTurn = nil
            let text = json["text"] as? String ?? ""
            lastHeard = text
            mirror()
            if let i = typed.firstIndex(of: text) {
                typed.remove(at: i)            // a typed turn coming back: already on screen
            } else if !text.isEmpty {
                items.append(ChatItem(who: .me, text: text))
            }
        case "command":
            // The phone's own commands (live_voice.PHONE_COMMANDS); the Quest's are ignored.
            let name = json["name"] as? String ?? ""
            if name.hasPrefix("navigate:") {
                let place = String(name.dropFirst("navigate:".count))
                Task { await navigator.start(place) }
            } else if name == "navigate_stop" {
                navigator.stop()
            } else if name == "navigate_faster" {
                navigator.takeFaster()
            } else if name == "navigate_keep" {
                navigator.keepRoute()
            } else if name == "photo" {
                Task { await takePhoto() }
            } else if name == "video_start" {
                Task { await startVideo() }
            } else if name == "video_stop" {
                Task { await stopVideo() }
            }
        case "stop_audio":
            audio.stopPlayback()
        case "ended":
            print("[live] ended: \(json["reason"] ?? "?")")
            audio.sending = false
            state = "idle"
        case "card":
            let card = Card(json)
            self.card = card
            if glassesMode, glasses.connected, !card.body.isEmpty {
                glasses.show(state: state, heard: card.title, reply: card.body, talking: inConversation)
            }
        case "look":
            let id = json["id"] as? Int ?? 0
            Task {
                // On the glasses, what he's looking at is their camera, never the phone's.
                // No glasses connected in glasses mode: no photo, and Jarvis answers without one.
                let jpeg = glassesMode ? await glasses.capturePhoto() : await camera.capture()
                if glassesMode {
                    // The camera stream had the glasses' Bluetooth link; give the headset audio a
                    // moment to come back, then rebuild it so his answer is heard.
                    try? await Task.sleep(for: .milliseconds(300))
                    audio.reset()
                }
                // No photo: say so at once (an empty frame), so Jarvis doesn't sit out his timeout.
                if jpeg == nil { print("[live] look \(id): no photo (\(glassesMode ? "glasses: \(glasses.status)" : "phone camera"))") }
                link.send(["type": "frame", "id": id, "jpeg": jpeg?.base64EncodedString() ?? ""])
            }
        default:
            break       // ready, and the Quest's headset commands
        }
    }

    // MARK: push

    @Published var pushEnabled = false
    @Published var pushStatus = ""

    /// Once paired: ask for notifications and give Jarvis this phone's push token.
    func setUpPush() async {
        pushEnabled = await PushDelegate.enable()
        pushStatus = pushEnabled ? "On" : "Off. Allow notifications for Jarvis in iPhone Settings."
        if pushEnabled { await PushDelegate.sendToken() }
    }

    func testPush() async {
        pushStatus = "Sending…"
        if let problem = await PushDelegate.sendToken() {
            pushStatus = problem
            return
        }
        do {
            try await API.post("/api/headset/push/test", [:])
            pushStatus = "Sent. It should arrive in a few seconds."
        } catch {
            pushStatus = error.localizedDescription
        }
    }

    /// Keep the glasses' display in step with the conversation.
    private func mirror() {
        guard glassesMode, glasses.connected else { return }
        let reply = jarvisTurn.flatMap { items.indices.contains($0) ? items[$0].text : nil } ?? ""
        glasses.show(state: state, heard: lastHeard, reply: reply, talking: inConversation)
    }

    // MARK: photos and video (GlassesCapture.swift)

    @Published private(set) var recording = false
    private var recorder: GlassesRecorder?
    private var recordingLimit: Task<Void, Never>?

    func takePhoto() async {
        guard glassesMode else { note("Photos come from the glasses: turn on glasses mode."); return }
        let jpeg = await glasses.takePhoto()
        try? await Task.sleep(for: .milliseconds(300))
        audio.reset()           // the camera had the glasses' Bluetooth link
        guard let jpeg else { tell("Photo", "The glasses didn't send a photo."); return }
        do {
            try await PhotoLibrary.save(photo: jpeg)
            tell("Photo", "Saved to your photos.")
        } catch {
            tell("Photo", error.localizedDescription)
        }
    }

    func startVideo() async {
        guard glassesMode else { note("Video comes from the glasses: turn on glasses mode."); return }
        guard recorder == nil else { return }
        let recorder = GlassesRecorder()
        self.recorder = recorder
        guard await recorder.start(on: glasses) else {
            self.recorder = nil
            tell("Video", "The glasses' camera wouldn't start.")
            return
        }
        recording = true
        glasses.onStopRecording = { [weak self] in Task { await self?.stopVideo() } }
        glasses.show(state: "idle", heard: "● Recording", reply: "Say \"stop recording\" or swipe down to stop.", talking: false)
        recordingLimit = Task { [weak self] in
            try? await Task.sleep(for: .seconds(GlassesRecorder.maxDuration))
            guard !Task.isCancelled else { return }
            await self?.stopVideo()
        }
    }

    func stopVideo() async {
        guard let recorder else { return }
        self.recorder = nil
        recording = false
        recordingLimit?.cancel()
        glasses.onStopRecording = nil
        let seconds = Int(Date().timeIntervalSince(recorder.startedAt))
        let file = await recorder.stop()
        try? await Task.sleep(for: .milliseconds(300))
        audio.reset()
        guard let file else { tell("Video", "Nothing was recorded."); return }
        do {
            try await PhotoLibrary.save(video: file)
            tell("Video", "Saved \(seconds / 60):\(String(format: "%02d", seconds % 60)) to your photos.")
        } catch {
            tell("Video", error.localizedDescription)
        }
    }

    /// A result on the phone and, in glasses mode, on their display.
    private func tell(_ title: String, _ text: String) {
        note("\(title): \(text)")
        if glassesMode, glasses.connected {
            glasses.show(state: "idle", heard: title, reply: text, talking: inConversation)
        }
    }

    private func note(_ text: String) {
        items.append(ChatItem(who: .note, text: text))
    }
}
