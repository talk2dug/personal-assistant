import AVFoundation
import UIKit

/// One photo from the back camera, for Jarvis's "look" (core/live_voice.py asks with
/// {"type":"look","id"} and waits 3.5 s for the frame). The camera runs only for that one
/// photo, and nothing is kept on the phone.
/// All its state is touched only on `queue` (and the delegate callback the session makes there).
final class CameraGrabber: NSObject, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    private let session = AVCaptureSession()
    private let output = AVCapturePhotoOutput()
    private let queue = DispatchQueue(label: "jarvis.camera")
    private var configured = false
    private var pending: CheckedContinuation<Data?, Never>?

    static func authorized() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized: return true
        case .notDetermined: return await AVCaptureDevice.requestAccess(for: .video)
        default: return false
        }
    }

    /// A JPEG no wider than 1280 px, or nil if the camera isn't available.
    func capture() async -> Data? {
        guard await Self.authorized() else { return nil }
        return await withCheckedContinuation { continuation in
            queue.async {
                guard self.configure() else { continuation.resume(returning: nil); return }
                self.pending = continuation
                if !self.session.isRunning { self.session.startRunning() }
                self.output.capturePhoto(with: AVCapturePhotoSettings(), delegate: self)
            }
        }
    }

    private func configure() -> Bool {
        if configured { return true }
        guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back),
              let input = try? AVCaptureDeviceInput(device: device) else { return false }
        session.beginConfiguration()
        session.sessionPreset = .photo
        // Leave the audio session to VoiceAudio: the live conversation keeps running.
        session.automaticallyConfiguresApplicationAudioSession = false
        if session.canAddInput(input) { session.addInput(input) }
        if session.canAddOutput(output) { session.addOutput(output) }
        session.commitConfiguration()
        configured = true
        return true
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishProcessingPhoto photo: AVCapturePhoto,
                     error: Error?) {
        var jpeg: Data?
        if error == nil, let data = photo.fileDataRepresentation(), let image = UIImage(data: data) {
            jpeg = Self.shrink(image)
        }
        session.stopRunning()
        pending?.resume(returning: jpeg)
        pending = nil
    }

    private static func shrink(_ image: UIImage, maxSide: CGFloat = 1280) -> Data? {
        let scale = min(1, maxSide / max(image.size.width, image.size.height))
        let size = CGSize(width: image.size.width * scale, height: image.size.height * scale)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let resized = UIGraphicsImageRenderer(size: size, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: size))
        }
        return resized.jpegData(compressionQuality: 0.75)
    }
}
