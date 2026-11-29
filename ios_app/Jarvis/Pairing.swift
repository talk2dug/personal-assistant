import Foundation

/// Pairing with Jarvis (assistant/core/paired_devices.py): ask for a code, show it, and poll
/// until the owner approves it on the Command Center; the approval hands back the token once.
enum Pairing {
    struct Request: Decodable {
        let request_id: Int
        let code: String
        let poll_secret: String
        let expires_in: Int
    }

    struct PollResult: Decodable {
        let status: String
        let token: String?
    }

    enum Failure: LocalizedError {
        case server(Int, String)
        case badAddress
        var errorDescription: String? {
            switch self {
            case .badAddress: return "The server address isn't valid."
            case .server(let code, let detail): return "Jarvis said \(code): \(detail)"
            }
        }
    }

    static func request(name: String) async throws -> Request {
        try await post("/api/pair/request", body: ["name": name])
    }

    static func poll(_ request: Request) async throws -> PollResult {
        try await post("/api/pair/poll", body: ["request_id": request.request_id,
                                                "poll_secret": request.poll_secret])
    }

    private static func post<T: Decodable>(_ path: String, body: [String: Any]) async throws -> T {
        guard let url = Settings.baseURL?.appending(path: path) else { throw Failure.badAddress }
        var req = URLRequest(url: url, timeoutInterval: 15)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await URLSession.shared.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard status == 200 else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw Failure.server(status, detail ?? String(decoding: data, as: UTF8.self))
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}
