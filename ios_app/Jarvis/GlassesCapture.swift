import AVFoundation
import MWDATCamera
import MWDATCore
import Photos
import UIKit

/// Photos and video with the glasses' camera, asked for by voice ("take a photo", "start
/// recording", "stop recording": live_voice.PHONE_COMMANDS) and saved to the phone's library.
/// The glasses' own capture button doesn't work while Jarvis holds their session.
///
/// - Photo: the beta full-resolution photo API (4032×3024), falling back to a still from the
///   video stream (720p) when it fails.
/// - Video: the SDK has no recording; its stream (720×1280, 30 fps, with the glasses' mics when
///   they come through) is written to a .mov here, then saved.
enum PhotoLibrary {
    static func save(photo data: Data) async throws {
        try await allowed()
        try await PHPhotoLibrary.shared().performChanges {
            PHAssetCreationRequest.forAsset().addResource(with: .photo, data: data, options: nil)
        }
    }

    static func save(video url: URL) async throws {
        try await allowed()
        try await PHPhotoLibrary.shared().performChanges {
            let options = PHAssetResourceCreationOptions()
            options.shouldMoveFile = true
            PHAssetCreationRequest.forAsset().addResource(with: .video, fileURL: url, options: options)
        }
    }

    private static func allowed() async throws {
        let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard status == .authorized || status == .limited else {
            throw NSError(domain: "Jarvis", code: 1,
                          userInfo: [NSLocalizedDescriptionKey: "Jarvis isn't allowed to add to Photos (Settings › Jarvis › Photos)."])
        }
    }
}

extension Glasses {
    /// A full-resolution JPEG from the glasses, or the stream's still if that fails.
    func takePhoto() async -> Data? {
        if let camera = await camera(StreamConfiguration()) {
            let photo = camera.photo
            let tokens = ListenerTokenBag()
            let box = PhotoBox()
            let data: Data? = await withCheckedContinuation { continuation in
                box.continuation = continuation
                photo.photoDataPublisher.listen { captured in
                    Task { @MainActor in box.finish(captured.imageData) }
                }.store(in: tokens)
                photo.errorPublisher.listen { error in
                    print("[glasses] photo error: \(error)")
                    Task { @MainActor in box.finish(nil) }
                }.store(in: tokens)
                photo.statePublisher.listen { state in
                    Task { @MainActor in
                        guard state == .started, !box.asked else { return }
                        box.asked = true
                        photo.capturePhoto(resolution: .full, quality: .high)
                    }
                }.store(in: tokens)
                photo.start()
                Task { @MainActor in
                    try? await Task.sleep(for: .seconds(30))       // a full-size photo over Bluetooth is slow
                    box.finish(nil)
                }
            }
            tokens.clear()
            photo.stop()
            camera.stop()
            print("[glasses] photo: \(data.map { "\($0.count)-byte full photo" } ?? "none; trying the stream")")
            if let data { return data }
        }
        return await capturePhoto()
    }
}

/// Writes the glasses' camera stream to a .mov. Frames arrive on the SDK's threads; everything
/// touching the writer runs on `queue`.
final class GlassesRecorder: @unchecked Sendable {
    static let maxDuration: TimeInterval = 10 * 60

    private let queue = DispatchQueue(label: "jarvis.recorder")
    private let url: URL
    private var writer: AVAssetWriter?
    private var videoInput: AVAssetWriterInput?
    private var audioInput: AVAssetWriterInput?
    private var started = false
    private var firstVideo: CMTime = .invalid
    private var audioOK = true
    private var frames = 0
    private var camera: Camera?
    private let tokens = ListenerTokenBag()

    private(set) var startedAt = Date()

    init() {
        url = FileManager.default.temporaryDirectory
            .appendingPathComponent("glasses-\(Int(Date().timeIntervalSince1970)).mov")
    }

    /// Starts streaming and writing; false if the camera couldn't be had.
    @MainActor
    func start(on glasses: Glasses) async -> Bool {
        let config = StreamConfiguration(videoCodec: .raw,
                                         audioCodec: .pcm(sampleRate: .rate48000, numberOfChannels: 1),
                                         resolution: .high, frameRate: 30)
        guard let camera = await glasses.camera(config) else { return false }
        self.camera = camera
        let stream = camera.stream
        stream.videoFramePublisher.listen { [weak self] frame in
            let buffer = frame.sampleBuffer
            self?.queue.async { self?.video(buffer) }
        }.store(in: tokens)
        stream.audioFramePublisher.listen { [weak self] frame in
            let pcm = frame.pcmBuffer, time = frame.presentationTimeStamp
            self?.queue.async { self?.audio(pcm, at: time) }
        }.store(in: tokens)
        stream.errorPublisher.listen { error in
            print("[recorder] stream error: \(error)")
        }.store(in: tokens)
        stream.start()
        startedAt = Date()
        print("[recorder] started")
        return true
    }

    /// Stops and finishes the file; its URL, or nil if nothing was recorded.
    func stop() async -> URL? {
        tokens.clear()
        camera?.stop()
        camera = nil
        return await withCheckedContinuation { continuation in
            queue.async {
                guard let writer = self.writer, self.started else {
                    print("[recorder] stopped with no frames")
                    continuation.resume(returning: nil)
                    return
                }
                self.videoInput?.markAsFinished()
                self.audioInput?.markAsFinished()
                writer.finishWriting {
                    print("[recorder] finished: \(self.frames) frames, status \(writer.status.rawValue) \(writer.error.map { "\($0)" } ?? "")")
                    continuation.resume(returning: writer.status == .completed ? self.url : nil)
                }
            }
        }
    }

    // MARK: on `queue`

    private func video(_ buffer: CMSampleBuffer) {
        if writer == nil { setUp(firstFrame: buffer) }
        guard let writer, let videoInput else { return }
        let time = CMSampleBufferGetPresentationTimeStamp(buffer)
        if !started {
            guard writer.startWriting() else { print("[recorder] can't write: \(String(describing: writer.error))"); return }
            writer.startSession(atSourceTime: time)
            firstVideo = time
            started = true
        }
        if videoInput.isReadyForMoreMediaData, videoInput.append(buffer) { frames += 1 }
    }

    private func audio(_ pcm: AVAudioPCMBuffer, at time: CMTime) {
        guard started, audioOK, let audioInput, audioInput.isReadyForMoreMediaData else { return }
        // Only if the mics share the video's clock; otherwise the clip is better silent than out of sync.
        if abs(CMTimeGetSeconds(CMTimeSubtract(time, firstVideo))) > 3600 {
            print("[recorder] audio clock doesn't match the video's; recording without sound")
            audioOK = false
            return
        }
        guard CMTimeCompare(time, firstVideo) >= 0, let sample = Self.sample(pcm, at: time) else { return }
        audioInput.append(sample)
    }

    private func setUp(firstFrame: CMSampleBuffer) {
        guard let image = CMSampleBufferGetImageBuffer(firstFrame) else {
            print("[recorder] frames carry no image")
            return
        }
        do {
            let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
            let video = AVAssetWriterInput(mediaType: .video, outputSettings: [
                AVVideoCodecKey: AVVideoCodecType.hevc,
                AVVideoWidthKey: CVPixelBufferGetWidth(image),
                AVVideoHeightKey: CVPixelBufferGetHeight(image),
            ])
            video.expectsMediaDataInRealTime = true
            writer.add(video)
            let audio = AVAssetWriterInput(mediaType: .audio, outputSettings: [
                AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48_000, AVNumberOfChannelsKey: 1,
                AVEncoderBitRateKey: 96_000,
            ])
            audio.expectsMediaDataInRealTime = true
            if writer.canAdd(audio) { writer.add(audio); audioInput = audio }
            self.writer = writer
            videoInput = video
            print("[recorder] writing \(CVPixelBufferGetWidth(image))×\(CVPixelBufferGetHeight(image))")
        } catch {
            print("[recorder] writer: \(error)")
        }
    }

    /// An AVAudioPCMBuffer as a CMSampleBuffer for the writer.
    private static func sample(_ pcm: AVAudioPCMBuffer, at time: CMTime) -> CMSampleBuffer? {
        var format: CMAudioFormatDescription?
        guard CMAudioFormatDescriptionCreate(allocator: nil, asbd: pcm.format.streamDescription, layoutSize: 0,
                                             layout: nil, magicCookieSize: 0, magicCookie: nil, extensions: nil,
                                             formatDescriptionOut: &format) == noErr, let format else { return nil }
        var timing = CMSampleTimingInfo(duration: CMTime(value: 1, timescale: CMTimeScale(pcm.format.sampleRate)),
                                        presentationTimeStamp: time, decodeTimeStamp: .invalid)
        var sample: CMSampleBuffer?
        guard CMSampleBufferCreate(allocator: nil, dataBuffer: nil, dataReady: false, makeDataReadyCallback: nil,
                                   refcon: nil, formatDescription: format, sampleCount: CMItemCount(pcm.frameLength),
                                   sampleTimingEntryCount: 1, sampleTimingArray: &timing, sampleSizeEntryCount: 0,
                                   sampleSizeArray: nil, sampleBufferOut: &sample) == noErr, let sample,
              CMSampleBufferSetDataBufferFromAudioBufferList(sample, blockBufferAllocator: nil,
                                                             blockBufferMemoryAllocator: nil, flags: 0,
                                                             bufferList: pcm.audioBufferList) == noErr
        else { return nil }
        return sample
    }
}
