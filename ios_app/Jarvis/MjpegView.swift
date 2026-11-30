import SwiftUI
import UIKit

/// A live MJPEG camera (ustreamer on the rovers, or the cockpit's camgw for RTSP cameras), shown
/// directly from the vehicle on the LAN. Frames are cut out of the byte stream by their JPEG start
/// and end markers, so it doesn't care what multipart boundary the server uses.
@MainActor
final class MjpegStream: NSObject, ObservableObject, URLSessionDataDelegate {
    @Published private(set) var image: UIImage?
    @Published private(set) var status = ""
    @Published private(set) var fps = 0

    private var session: URLSession?
    private var task: URLSessionDataTask?
    private var buffer = Data()
    private var url: URL?
    private var frames = 0
    private var fpsWindow = Date()
    private var retry: Task<Void, Never>?

    func play(_ url: URL?) {
        guard url != self.url else { return }
        stop()
        self.url = url
        image = nil
        guard let url else { status = "No camera"; return }
        status = "Connecting…"
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 8
        config.timeoutIntervalForResource = .infinity
        let s = URLSession(configuration: config, delegate: self, delegateQueue: .main)
        session = s
        task = s.dataTask(with: url)
        task?.resume()
    }

    func stop() {
        retry?.cancel()
        task?.cancel()
        session?.invalidateAndCancel()
        session = nil
        task = nil
        buffer.removeAll()
        url = nil
    }

    nonisolated func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        MainActor.assumeIsolated { self.take(data) }
    }

    nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        MainActor.assumeIsolated {
            guard session === self.session, let url = self.url else { return }
            self.status = "Camera dropped; retrying…"
            self.retry = Task { [weak self] in
                try? await Task.sleep(for: .seconds(2))
                guard !Task.isCancelled, let self else { return }
                self.url = nil
                self.play(url)
            }
        }
    }

    private func take(_ data: Data) {
        buffer.append(data)
        // Show only the newest complete frame; drop anything older.
        var newest: Data?
        while let start = buffer.firstRange(of: Data([0xFF, 0xD8])),
              let end = buffer[start.upperBound...].firstRange(of: Data([0xFF, 0xD9])) {
            newest = Data(buffer[start.lowerBound..<end.upperBound])
            buffer = Data(buffer[end.upperBound...])
        }
        if buffer.count > 4_000_000 { buffer.removeAll() }       // never found an end marker: start over
        guard let newest, let frame = UIImage(data: newest) else { return }
        image = frame
        status = ""
        frames += 1
        let now = Date()
        if now.timeIntervalSince(fpsWindow) >= 1 {
            fps = frames
            frames = 0
            fpsWindow = now
        }
    }
}

struct MjpegView: View {
    let url: URL?
    @StateObject private var stream = MjpegStream()

    var body: some View {
        ZStack {
            Color.black
            if let image = stream.image {
                Image(uiImage: image).resizable().scaledToFit()
            }
            if !stream.status.isEmpty {
                Text(stream.status).font(.footnote).foregroundStyle(.secondary)
            }
        }
        .overlay(alignment: .bottomTrailing) {
            if stream.image != nil {
                Text("\(stream.fps) fps").font(.caption2.monospacedDigit())
                    .padding(4).background(.black.opacity(0.5), in: RoundedRectangle(cornerRadius: 4)).padding(6)
            }
        }
        .onAppear { stream.play(url) }
        .onChange(of: url) { _, new in stream.play(new) }
        .onDisappear { stream.stop() }
    }
}
