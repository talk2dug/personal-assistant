import Foundation

/// The live voice socket (assistant/web/routes/live.py, protocol in core/live_voice.py).
///
/// Up: binary 16 kHz mono s16le PCM, and JSON {start, end, text, played, frame}.
/// Down: JSON {ready, state, hearing, heard, say, stop_audio, ended, card, command, look};
/// a `say` with audio:true is followed by exactly one binary WAV.
final class LiveLink: NSObject, URLSessionWebSocketDelegate {
    enum Event {
        case open
        case message([String: Any])
        case say(seq: Int, text: String, wav: Data?)
        case closed(code: Int, reason: String)
    }

    var onEvent: ((Event) -> Void)?

    private var session: URLSession!
    private var task: URLSessionWebSocketTask?
    private var pendingSay: [String: Any]?
    private var pingTimer: Timer?

    override init() {
        super.init()
        session = URLSession(configuration: .default, delegate: self, delegateQueue: .main)
    }

    func connect(client: String) {
        disconnect()
        guard let base = Settings.baseURL, let token = Settings.token,
              var parts = URLComponents(url: base.appending(path: "/api/live"), resolvingAgainstBaseURL: false)
        else { return }
        parts.scheme = parts.scheme == "https" ? "wss" : "ws"
        parts.queryItems = [URLQueryItem(name: "client", value: client)]
        guard let url = parts.url else { return }
        var request = URLRequest(url: url)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let task = session.webSocketTask(with: request)
        task.maximumMessageSize = 16 * 1024 * 1024
        self.task = task
        task.resume()
        receive(on: task)
    }

    func disconnect() {
        pingTimer?.invalidate()
        pingTimer = nil
        task?.cancel(with: .normalClosure, reason: nil)
        task = nil
        pendingSay = nil
    }

    var isOpen: Bool { task?.state == .running }

    func send(_ json: [String: Any]) {
        guard let task, let data = try? JSONSerialization.data(withJSONObject: json),
              let text = String(data: data, encoding: .utf8) else { return }
        task.send(.string(text)) { _ in }
    }

    func send(audio: Data) {
        task?.send(.data(audio)) { _ in }
    }

    // MARK: receive

    private func receive(on task: URLSessionWebSocketTask) {
        task.receive { [weak self] result in
            guard let self, task === self.task else { return }
            switch result {
            case .failure:
                return      // the delegate reports the close
            case .success(.string(let text)):
                if let data = text.data(using: .utf8),
                   let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    self.handle(json)
                }
            case .success(.data(let data)):
                if let say = self.pendingSay {
                    self.pendingSay = nil
                    self.emitSay(say, wav: data)
                }
            @unknown default:
                break
            }
            self.receive(on: task)
        }
    }

    private func handle(_ json: [String: Any]) {
        if json["type"] as? String == "say" {
            if json["audio"] as? Bool == true {
                pendingSay = json       // its WAV is the next binary frame
            } else {
                emitSay(json, wav: nil)
            }
            return
        }
        onEvent?(.message(json))
    }

    private func emitSay(_ json: [String: Any], wav: Data?) {
        onEvent?(.say(seq: json["seq"] as? Int ?? 0, text: json["text"] as? String ?? "", wav: wav))
    }

    // MARK: URLSessionWebSocketDelegate

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didOpenWithProtocol protocol: String?) {
        guard webSocketTask === task else { return }
        pingTimer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            self?.task?.sendPing { _ in }
        }
        onEvent?(.open)
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        guard webSocketTask === task else { return }
        finish(code: closeCode.rawValue, reason: reason.map { String(decoding: $0, as: UTF8.self) } ?? "")
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard task === self.task else { return }
        // A refused upgrade (4401 before accept) arrives here as an HTTP 403 handshake failure.
        let http = (task.response as? HTTPURLResponse)?.statusCode
        let ws = (task as? URLSessionWebSocketTask)?.closeCode.rawValue ?? 0
        finish(code: ws != 0 ? ws : (http == 403 ? 4401 : -1), reason: error?.localizedDescription ?? "")
    }

    private func finish(code: Int, reason: String) {
        pingTimer?.invalidate()
        pingTimer = nil
        task = nil
        pendingSay = nil
        onEvent?(.closed(code: code, reason: reason))
    }
}
