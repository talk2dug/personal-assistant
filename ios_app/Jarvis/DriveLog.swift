import CoreLocation
import Foundation
import MapKit

/// A record of one drive with directions, so a drive that went wrong can be replayed through
/// Guidance.swift on the Mac (tools/drive_sim) instead of guessed at. Before this the phone
/// only printed to a console nobody was watching, and "it jumped ahead" had nothing behind it.
///
/// JSON lines in Documents/DriveLogs/<yyyyMMdd-HHmmss>-<destination>.jsonl (visible in the
/// Files app): `start`, a `route` for every route taken (reroutes and faster routes too),
/// every GPS `fix` with what the guidance made of it, and every prompt `say`-d. Posted to
/// Jarvis (/api/headset/drive-logs, routes/drive_logs.py) when the drive ends; anything that
/// didn't make it goes up with the next drive.
@MainActor
final class DriveLog {
    private var handle: FileHandle?
    private var url: URL?
    private let started = Date()

    static var folder: URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent("DriveLogs")
    }

    init(destination: String, from here: CLLocation) {
        let stamp = DateFormatter()
        stamp.dateFormat = "yyyyMMdd-HHmmss"
        stamp.locale = Locale(identifier: "en_US_POSIX")
        let words = String(destination.lowercased().map { $0.isASCII && ($0.isLetter || $0.isNumber) ? $0 : "-" })
            .split(separator: "-").joined(separator: "-")
        let slug = String(words.prefix(40))
        let name = stamp.string(from: started) + (slug.isEmpty ? "" : "-\(slug)")
        let url = Self.folder.appendingPathComponent("\(name).jsonl")
        try? FileManager.default.createDirectory(at: Self.folder, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: url.path, contents: nil)
        self.url = url
        handle = try? FileHandle(forWritingTo: url)
        write(["type": "start", "destination": destination, "lat": here.coordinate.latitude,
               "lon": here.coordinate.longitude])
    }

    func route(_ route: MKRoute, why: String) {
        let steps: [[String: Any]] = route.steps.enumerated().map { index, step in
            let pts = step.polyline.points()
            let coords = (0..<step.polyline.pointCount).map { i -> [Double] in
                let c = pts[i].coordinate
                return [(c.latitude * 1e6).rounded() / 1e6, (c.longitude * 1e6).rounded() / 1e6]
            }
            return ["i": index, "text": step.instructions, "distance": step.distance.rounded(), "points": coords]
        }
        write(["type": "route", "why": why, "name": route.name, "seconds": route.expectedTravelTime.rounded(),
               "steps": steps])
    }

    func fix(_ location: CLLocation, _ result: GuidanceUpdate, progress: Double?) {
        var line: [String: Any] = [
            "type": "fix", "lat": location.coordinate.latitude, "lon": location.coordinate.longitude,
            "acc": location.horizontalAccuracy.rounded(), "speed": (location.speed * 10).rounded() / 10,
            "course": location.course.rounded(), "state": "\(result.state)",
            "to_turn": result.toTurn.rounded(), "card": result.showCard,
        ]
        if let progress { line["progress"] = progress.rounded() }
        if let step = result.nextStep { line["next"] = step }
        write(line)
    }

    func say(_ text: String) { write(["type": "say", "text": text]) }

    func note(_ text: String) { write(["type": "note", "text": text]) }

    /// Closes the file and posts it, with any earlier drive that didn't get through.
    func finish() {
        write(["type": "end"])
        try? handle?.close()
        handle = nil
        Task { await Self.uploadPending() }
    }

    private func write(_ fields: [String: Any]) {
        guard let handle else { return }
        var fields = fields
        fields["t"] = (Date().timeIntervalSince(started) * 10).rounded() / 10
        guard let data = try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys]) else { return }
        handle.write(data)
        handle.write(Data([0x0A]))
    }

    /// Posts every finished log not yet on Jarvis, then moves it into DriveLogs/sent.
    static func uploadPending() async {
        let fm = FileManager.default
        let sent = folder.appendingPathComponent("sent")
        try? fm.createDirectory(at: sent, withIntermediateDirectories: true)
        let files = (try? fm.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        for file in files where file.pathExtension == "jsonl" {
            // Only finished drives: the last line is "end", or it's from an earlier run of the app.
            let text = (try? String(contentsOf: file, encoding: .utf8)) ?? ""
            let age = (try? file.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate)
                .map { Date().timeIntervalSince($0) } ?? 0
            guard text.contains("\"type\":\"end\"") || age > 600 else { continue }
            do {
                try await API.upload("/api/headset/drive-logs/\(file.deletingPathExtension().lastPathComponent)", file: file)
                try? fm.moveItem(at: file, to: sent.appendingPathComponent(file.lastPathComponent))
                print("[drivelog] sent \(file.lastPathComponent)")
            } catch {
                print("[drivelog] couldn't send \(file.lastPathComponent): \(error)")
            }
        }
    }
}
