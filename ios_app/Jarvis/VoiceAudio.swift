import AVFoundation

/// Microphone up and Jarvis's voice down, through one AVAudioEngine.
///
/// Voice processing is on for the input, which gives echo cancellation against what the
/// engine itself plays, so Jarvis's voice from the speaker isn't heard as him being
/// interrupted. That only works while playback goes through this same engine, which is why
/// replies play on `player` and not an AVAudioPlayer.
final class VoiceAudio {
    /// 16 kHz mono s16le, the format the live socket expects (core/live_voice.py).
    var onPCM: ((Data) -> Void)?
    /// Read on the audio thread; a stale read only costs one buffer.
    var sending = false

    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let playFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
    private let sendFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000,
                                           channels: 1, interleaved: true)!
    private var micConverter: AVAudioConverter?
    private var attached = false
    private var observer: NSObjectProtocol?

    var isRunning: Bool { engine.isRunning }
    private var routeObserver: NSObjectProtocol?

    /// The Meta glasses (or AirPods) as a Bluetooth headset: make their mic the input, which
    /// takes the output with it. iOS doesn't always switch on its own once voice processing
    /// is on, and .defaultToSpeaker would otherwise keep Jarvis on the phone's speaker.
    static func isGlasses(_ name: String) -> Bool {
        let n = name.lowercased()
        return n.contains("meta") || n.contains("ray-ban") || n.contains("rayban")
    }

    private func preferHeadset() {
        let session = AVAudioSession.sharedInstance()
        let inputs = session.availableInputs ?? []
        print("[audio] inputs: \(inputs.map { "\($0.portName) (\($0.portType.rawValue))" })")
        // Only the glasses, by name: other Bluetooth "headsets" pair with the phone too (simrig,
        // a PC, shows up as one), and choosing one of those leaves Jarvis listening to nothing.
        if let headset = inputs.first(where: { $0.portType == .bluetoothHFP && Self.isGlasses($0.portName) }),
           session.preferredInput?.uid != headset.uid {
            do {
                try session.setPreferredInput(headset)
                print("[audio] using \(headset.portName)")
            } catch {
                print("[audio] couldn't select \(headset.portName): \(error)")
            }
        }
        print("[audio] route: \(session.currentRoute.outputs.map { "\($0.portName) (\($0.portType.rawValue))" })")
    }

    func start() throws {
        if engine.isRunning { return }
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .voiceChat,
                                options: [.defaultToSpeaker, .allowBluetoothHFP])
        try session.setActive(true)
        preferHeadset()
        if routeObserver == nil {
            routeObserver = NotificationCenter.default.addObserver(
                forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main
            ) { [weak self] _ in self?.preferHeadset() }
        }

        let input = engine.inputNode
        if !input.isVoiceProcessingEnabled {
            try input.setVoiceProcessingEnabled(true)
        }
        if !attached {
            engine.attach(player)
            engine.connect(player, to: engine.mainMixerNode, format: playFormat)
            attached = true
            observer = NotificationCenter.default.addObserver(
                forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
            ) { [weak self] _ in self?.restart() }
        }
        // Voice processing changes the output unit's format; the mixer's implicit link to it can
        // be left at the old one and play into nothing. Link it again at what the output wants now.
        let outFormat = engine.outputNode.outputFormat(forBus: 0)
        let mixFormat = AVAudioFormat(standardFormatWithSampleRate: outFormat.sampleRate,
                                      channels: max(outFormat.channelCount, 1))
        engine.connect(engine.mainMixerNode, to: engine.outputNode, format: mixFormat)
        engine.mainMixerNode.outputVolume = 1
        player.volume = 1
        let inFormat = input.outputFormat(forBus: 0)
        print("[audio] start: VP=\(input.isVoiceProcessingEnabled) out=\(outFormat) mix=\(String(describing: mixFormat)) in=\(inFormat)")
        micConverter = AVAudioConverter(from: inFormat, to: sendFormat)
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: inFormat) { [weak self] buffer, _ in
            self?.micBuffer(buffer)
        }
        engine.prepare()
        try engine.start()
        player.play()
    }

    func stop() {
        sending = false
        engine.inputNode.removeTap(onBus: 0)
        player.stop()
        engine.stop()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// Tear the audio down and bring it back, keeping `sending`. The glasses' camera stream takes
    /// over their Bluetooth link; when it stops, the headset audio doesn't come back on its own and
    /// the engine (still "running", no route change) plays into nothing.
    func reset() {
        guard engine.isRunning else { return }
        print("[audio] reset after the glasses' camera")
        engine.inputNode.removeTap(onBus: 0)
        player.stop()
        engine.stop()
        try? AVAudioSession.sharedInstance().setActive(false)
        do { try start() } catch { print("[audio] engine wouldn't restart: \(error)") }
    }

    /// A route change (AirPods in, a call) stops the engine; bring it back as it was.
    private func restart() {
        print("[audio] configuration changed, engine running=\(engine.isRunning)")
        guard !engine.isRunning else { return }
        engine.inputNode.removeTap(onBus: 0)
        try? start()
    }

    // MARK: microphone

    private func micBuffer(_ buffer: AVAudioPCMBuffer) {
        guard sending, let converter = micConverter else { return }
        let ratio = sendFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 32
        guard let out = AVAudioPCMBuffer(pcmFormat: sendFormat, frameCapacity: capacity) else { return }
        var fed = false
        var error: NSError?
        converter.convert(to: out, error: &error) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard error == nil, out.frameLength > 0, let samples = out.int16ChannelData else { return }
        onPCM?(Data(bytes: samples[0], count: Int(out.frameLength) * 2))
    }

    // MARK: playback

    /// Queue one WAV chunk; `done` fires when it has played (or been dropped by stopPlayback).
    func play(wav: Data, done: @escaping () -> Void) {
        guard let buffer = decode(wav) else {
            print("[audio] couldn't decode a \(wav.count)-byte WAV, header: \(wav.prefix(44).map { String(format: "%02x", $0) }.joined())")
            done(); return
        }
        if !engine.isRunning {
            do { try start() } catch { print("[audio] engine wouldn't start: \(error)") }
        }
        let route = AVAudioSession.sharedInstance().currentRoute.outputs.map { "\($0.portType.rawValue)" }
        print("[audio] playing \(buffer.frameLength) frames, engine running=\(engine.isRunning), player=\(player.isPlaying), route=\(route), volume=\(AVAudioSession.sharedInstance().outputVolume)")
        let queued = Date()
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { _ in
            print("[audio] chunk played back after \(String(format: "%.1f", Date().timeIntervalSince(queued)))s")
            DispatchQueue.main.async(execute: done)
        }
        if !player.isPlaying { player.play() }
    }

    /// He talked over Jarvis: drop what's playing and everything queued.
    func stopPlayback() {
        player.stop()
        if engine.isRunning { player.play() }
    }

    private func decode(_ wav: Data) -> AVAudioPCMBuffer? {
        let url = FileManager.default.temporaryDirectory.appending(path: "jarvis-\(UUID().uuidString).wav")
        defer { try? FileManager.default.removeItem(at: url) }
        guard (try? wav.write(to: url)) != nil else { return nil }
        let file: AVAudioFile
        do { file = try AVAudioFile(forReading: url) } catch { print("[audio] AVAudioFile: \(error)"); return nil }
        print("[audio] wav \(file.fileFormat) length \(file.length)")
        guard
              let source = AVAudioPCMBuffer(pcmFormat: file.processingFormat,
                                            frameCapacity: AVAudioFrameCount(file.length)),
              (try? file.read(into: source)) != nil
        else { return nil }
        if source.format == playFormat { return source }
        guard let converter = AVAudioConverter(from: source.format, to: playFormat) else { return nil }
        let ratio = playFormat.sampleRate / source.format.sampleRate
        let capacity = AVAudioFrameCount(Double(source.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: playFormat, frameCapacity: capacity) else { return nil }
        var fed = false
        var error: NSError?
        converter.convert(to: out, error: &error) { _, status in
            if fed { status.pointee = .endOfStream; return nil }
            fed = true
            status.pointee = .haveData
            return source
        }
        if let error { print("[audio] convert: \(error)") }
        return error == nil ? out : nil
    }
}
