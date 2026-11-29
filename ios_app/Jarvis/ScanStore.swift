import CoreLocation
import Foundation

/// One finished scan: a folder in Documents/Scans/<id>/ holding the files and meta.json.
/// Documents is shared with the Files app, so an STL can be AirDropped straight to the slicer.
struct ScanRecord: Codable, Identifiable, Hashable {
    enum Kind: String, Codable, CaseIterable {
        case room, area, object
        var title: String {
            switch self {
            case .room: return "Room"
            case .area: return "Outdoor area"
            case .object: return "Object"
            }
        }
        var symbol: String {
            switch self {
            case .room: return "cube.transparent"
            case .area: return "tree"
            case .object: return "cube"
            }
        }
    }

    struct GridInfo: Codable, Hashable {
        var resolution: Float
        var width: Int
        var height: Int
        var originX: Float
        var originY: Float
        var mappedM2: Float
        var stepHeight: Float
        var clearance: Float
    }

    var id: String
    var kind: Kind
    var name: String
    var created: Date
    var files: [String]
    var summary: String
    /// The scan's id on Jarvis once every file is up.
    var uploaded: String?
    var latitude: Double?
    var longitude: Double?
    var accuracyM: Double?
    /// Compass bearing (true) of the map's +y axis. 0 when the scan was north-aligned.
    var mapYHeadingDeg: Double?
    var northAligned: Bool = false
    var grid: GridInfo?
    var triangles: Int?
    /// Object scans: printed size in millimetres (x, y, z), before any scaling in the slicer.
    var sizeMM: [Float]?
}

@MainActor
final class ScanStore: ObservableObject {
    static let shared = ScanStore()

    @Published private(set) var scans: [ScanRecord] = []
    @Published private(set) var uploading: [String: Double] = [:]
    @Published var lastError: String?

    let root: URL = {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let url = docs.appending(path: "Scans", directoryHint: .isDirectory)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }()

    private init() { load() }

    func folder(for id: String) -> URL { root.appending(path: id, directoryHint: .isDirectory) }
    func file(_ name: String, of scan: ScanRecord) -> URL { folder(for: scan.id).appending(path: name) }

    /// A fresh, empty folder for a scan about to be written.
    nonisolated static func newScan(kind: ScanRecord.Kind) -> (id: String, folder: URL) {
        let f = DateFormatter()
        f.dateFormat = "yyyyMMdd-HHmmss"
        let id = "\(f.string(from: Date()))-\(kind.rawValue)"
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let url = docs.appending(path: "Scans/\(id)", directoryHint: .isDirectory)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return (id, url)
    }

    func load() {
        let fm = FileManager.default
        let dirs = (try? fm.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)) ?? []
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        scans = dirs.compactMap { dir in
            guard let data = try? Data(contentsOf: dir.appending(path: "meta.json")) else { return nil }
            return try? decoder.decode(ScanRecord.self, from: data)
        }
        .sorted { $0.created > $1.created }
    }

    func save(_ scan: ScanRecord) {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        if let data = try? encoder.encode(scan) {
            try? data.write(to: folder(for: scan.id).appending(path: "meta.json"))
        }
        if let i = scans.firstIndex(where: { $0.id == scan.id }) { scans[i] = scan } else { scans.insert(scan, at: 0) }
    }

    func rename(_ scan: ScanRecord, to name: String) {
        var s = scan
        s.name = name
        save(s)
    }

    func delete(_ scan: ScanRecord) {
        try? FileManager.default.removeItem(at: folder(for: scan.id))
        scans.removeAll { $0.id == scan.id }
        if let remote = scan.uploaded {
            Task { _ = try? await API.delete("/api/headset/scans/\(remote)") }
        }
    }

    /// Creates the scan on Jarvis (routes/scans.py), then streams each file up.
    func upload(_ scan: ScanRecord) async {
        guard uploading[scan.id] == nil else { return }
        uploading[scan.id] = 0
        defer { uploading[scan.id] = nil }
        do {
            let encoder = JSONEncoder()
            encoder.dateEncodingStrategy = .iso8601
            var meta = try JSONSerialization.jsonObject(with: encoder.encode(scan)) as? [String: Any] ?? [:]
            meta["phone_id"] = scan.id
            let created = try await API.post("/api/headset/scans", meta)
            guard let remote = (try JSONSerialization.jsonObject(with: created) as? [String: Any])?["id"] as? String else {
                throw API.Failure.status(0, "Jarvis didn't return a scan id.")
            }
            for (i, name) in scan.files.enumerated() {
                try await API.upload("/api/headset/scans/\(remote)/files/\(name)", file: file(name, of: scan))
                uploading[scan.id] = Double(i + 1) / Double(max(1, scan.files.count))
            }
            var done = scan
            done.uploaded = remote
            save(done)
            lastError = nil
        } catch {
            lastError = "Upload failed: \(error.localizedDescription)"
        }
    }
}

/// One location fix and compass heading for a scan's metadata. Gives up after a few seconds
/// (indoors there may be no fix at all), and never blocks a scan.
final class ScanLocation: NSObject, CLLocationManagerDelegate {
    private let manager = CLLocationManager()
    private(set) var location: CLLocation?
    private(set) var heading: CLLocationDirection?

    override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBest
    }

    func start() {
        manager.requestWhenInUseAuthorization()
        manager.startUpdatingLocation()
        if CLLocationManager.headingAvailable() { manager.startUpdatingHeading() }
    }

    func stop() {
        manager.stopUpdatingLocation()
        manager.stopUpdatingHeading()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let best = locations.last, best.horizontalAccuracy >= 0 else { return }
        if location == nil || best.horizontalAccuracy <= (location?.horizontalAccuracy ?? .infinity) { location = best }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateHeading newHeading: CLHeading) {
        // The first good reading only: it's the direction the phone faced when the scan began.
        if heading == nil, newHeading.trueHeading >= 0, newHeading.headingAccuracy >= 0 { heading = newHeading.trueHeading }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {}

    func apply(to scan: inout ScanRecord) {
        if let location {
            scan.latitude = location.coordinate.latitude
            scan.longitude = location.coordinate.longitude
            scan.accuracyM = location.horizontalAccuracy
        }
    }
}
