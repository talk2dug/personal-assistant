import Foundation

/// REST calls with the paired-device token. The token is only accepted on /api/headset/* and
/// /api/printers* (assistant/web/auth.py), which is everything the phone's screens need.
enum API {
    enum Failure: LocalizedError {
        case notPaired
        case status(Int, String)
        var errorDescription: String? {
            switch self {
            case .notPaired: return "This iPhone isn't paired."
            case .status(401, _): return "Jarvis no longer recognises this phone."
            case .status(let code, let detail): return detail.isEmpty ? "Jarvis said \(code)." : detail
            }
        }
    }

    static func get<T: Decodable>(_ path: String, as type: T.Type = T.self) async throws -> T {
        try JSONDecoder().decode(T.self, from: try await send(path, method: "GET", body: nil))
    }

    @discardableResult
    static func post(_ path: String, _ body: [String: Any]) async throws -> Data {
        try await send(path, method: "POST", body: body)
    }

    /// base + path, keeping any "?query" in the path (appending(path:) would percent-encode the "?").
    static func url(_ base: URL, _ path: String) -> URL {
        let parts = path.split(separator: "?", maxSplits: 1)
        let url = base.appending(path: String(parts[0]))
        guard parts.count == 2, var c = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return url }
        c.percentEncodedQuery = String(parts[1])
        return c.url ?? url
    }

    /// Raw bytes (a GLB, a camera snapshot).
    static func data(_ path: String) async throws -> Data {
        try await send(path, method: "GET", body: nil)
    }

    @discardableResult
    static func delete(_ path: String) async throws -> Data {
        try await send(path, method: "DELETE", body: nil)
    }

    /// Streams a file as the raw request body (LiDAR meshes can be hundreds of MB).
    static func upload(_ path: String, file: URL) async throws {
        guard let base = Settings.baseURL, let token = Settings.token else { throw Failure.notPaired }
        var request = URLRequest(url: url(base, path), timeoutInterval: 600)
        request.httpMethod = "POST"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        let (data, response) = try await URLSession.shared.upload(for: request, fromFile: file)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw Failure.status(code, detail ?? "")
        }
    }

    /// A URL that carries the token in the query, for images (AsyncImage can't set headers).
    static func mediaURL(_ path: String) -> URL? {
        guard let base = Settings.baseURL, let token = Settings.token,
              var parts = URLComponents(url: url(base, path), resolvingAgainstBaseURL: false)
        else { return nil }
        parts.queryItems = (parts.queryItems ?? []) + [URLQueryItem(name: "token", value: token),
                            URLQueryItem(name: "t", value: String(Int(Date().timeIntervalSince1970)))]
        return parts.url
    }

    private static func send(_ path: String, method: String, body: [String: Any]?) async throws -> Data {
        guard let base = Settings.baseURL, let token = Settings.token else { throw Failure.notPaired }
        var request = URLRequest(url: url(base, path), timeoutInterval: 20)
        request.httpMethod = method
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw Failure.status(code, detail ?? "")
        }
        return data
    }
}

/// A JSON value that may arrive as a string or a number; shown as text.
struct Flex: Decodable, CustomStringConvertible {
    let description: String
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let s = try? c.decode(String.self) { description = s }
        else if let i = try? c.decode(Int.self) { description = String(i) }
        else if let d = try? c.decode(Double.self) { description = d.rounded() == d ? String(Int(d)) : String(format: "%.1f", d) }
        else if let b = try? c.decode(Bool.self) { description = b ? "yes" : "no" }
        else { description = "" }
    }
}

// MARK: /api/headset/board (routes/headset.py board + trimmers)

struct Board: Decodable {
    let info: Info?
    let agenda: [AgendaEntry]?
    let needs: [Need]?
    let home: [Room]?
    let readouts: [Readout]?

    struct Info: Decodable {
        let weather: Weather?
        let next: Next?
    }
    struct Weather: Decodable {
        let temp: Flex?
        let unit: String?
        let condition: String?
        let high: Flex?
        let low: Flex?
    }
    struct Next: Decodable {
        let title: String?
        let when: String?
        let detail: String?
    }
    struct AgendaEntry: Decodable, Identifiable {
        var id: String { "\(date ?? "")|\(time ?? "")|\(title ?? "")" }
        let date: String?
        let time: String?
        let kind: String?
        let title: String?
        let urgent: Bool?
        let amount: Flex?
    }
    struct Need: Decodable, Identifiable {
        let id: Int?
        let title: String?
        let why: String?
        let from: String?
        let project: String?
    }
    struct Room: Decodable, Identifiable {
        var id: String { name ?? "" }
        let name: String?
        let on: Int?
        let tiles: [Tile]?
    }
    struct Tile: Decodable, Identifiable {
        var id: String { entity_id ?? name ?? "" }
        let entity_id: String?
        let name: String?
        let domain: String?
        let on: Bool?
        let available: Bool?
    }
    struct Readout: Decodable, Identifiable {
        var id: String { label ?? "" }
        let label: String?
        let value: String?
        let sub: String?
    }
}

// MARK: /api/printers (routes/printers.py fleet)

struct Fleet: Decodable {
    let printers: [Printer]
    let materials: [String]?
}

struct Printer: Decodable, Identifiable {
    var id: String { name }
    let name: String
    let location: String?
    let state: String?
    let message: String?
    let file: String?
    let progress: Double?
    let remaining_min: Int?
    let layer: Int?
    let layers: Int?
    let nozzle: Temp?
    let bed: Temp?
    let camera: Bool?
    let job: Job?

    struct Temp: Decodable {
        let temp: Int?
        let target: Int?
    }
    struct Job: Decodable {
        let name: String?
        let status: String?
    }
}
