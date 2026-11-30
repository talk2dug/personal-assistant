import CoreLocation
import Foundation

/// The rover fleet as the iPad sees it (Rover_Jarvis: cockpit/cockpit.py, rover/rover_core.py).
///
/// Field rule (2026-11-15): nothing real-time passes through Jarvis. The iPad talks to the field LAN
/// directly, like the Quest's RoverDirect.cs:
///   cockpit Pi  http://<cockpit>:8200/status   vehicles, which one is selected, armed, settings (1 Hz poll)
///               POST /select {"id"}, POST /settings {cap_frac, expo, lights, disarm}  (never arms)
///   vehicle     ws://<host>:8110/hud           telemetry at 10 Hz
///               GET/PUT /mission, POST /mission/active   (on the same :8110)
///   video       http://<host>:8080/stream (ustreamer), or the cockpit's camgw for RTSP vehicles
///   Jarvis      /api/headset/drive             fallback: the LAN address the rover last reported
/// The vehicles' UDP beacons (:5006) aren't used: iOS only delivers broadcasts to apps with Apple's
/// multicast entitlement, so the cockpit's vehicle list stands in for them.
///
/// Driving stays on the cockpit's sticks / pad (his call, 2026-11-29: "decide later"). The iPad
/// can disarm, as any cockpit console can.
@MainActor
final class FleetModel: ObservableObject {
    struct Vehicle: Identifiable, Equatable {
        let id: String
        var name: String
        var kind: String
        var host: String
        var coordinate: CLLocationCoordinate2D?
        var heading: Double?
        var live: Bool
        var armed: Bool
        var volts: Double?
        var drive: String
        var rtsp: String?
        var here: Bool
        var hudPort = 8110
        var cameraPort = 8080

        static func == (a: Vehicle, b: Vehicle) -> Bool {
            a.id == b.id && a.host == b.host && a.here == b.here && a.armed == b.armed && a.live == b.live
                && a.heading == b.heading && a.coordinate?.latitude == b.coordinate?.latitude
                && a.coordinate?.longitude == b.coordinate?.longitude && a.volts == b.volts && a.name == b.name
        }
    }

    struct Waypoint: Identifiable, Equatable {
        let id = UUID()
        var coordinate: CLLocationCoordinate2D
        var name: String
        static func == (a: Waypoint, b: Waypoint) -> Bool { a.id == b.id }
    }

    struct Mission {
        var name = "Mission"
        var mode = "guide"
        var arriveM = 3.0
        var waypoints: [Waypoint] = []
        var active = false
        var idx = 0
        var rev = -1
    }

    @Published var cockpitHost: String {
        didSet { UserDefaults.standard.set(cockpitHost, forKey: "cockpit_host"); nextPoll = .distantPast }
    }
    /// A vehicle to use when there's no cockpit on the Wi-Fi (its LAN or Tailscale address).
    @Published var manualHost: String {
        didSet { UserDefaults.standard.set(manualHost, forKey: "rover_manual_host") }
    }
    @Published private(set) var cockpitOK = false
    @Published private(set) var cockpitNote = ""
    @Published private(set) var settings: [String: Any] = [:]
    @Published private(set) var vehicles: [Vehicle] = []
    @Published private(set) var selectedID: String?
    @Published private(set) var telemetry: [String: Any]?
    @Published private(set) var telemetryAt: Date?
    @Published private(set) var hudStatus = "Looking for vehicles…"
    @Published var mission = Mission()
    @Published var missionDirty = false
    @Published var flash: String?

    var selected: Vehicle? { vehicles.first { $0.id == selectedID } }
    var cockpitArmed: Bool { settings["armed"] as? Bool ?? false }

    private var nextPoll = Date.distantPast
    private var running = false
    private var hud: URLSessionWebSocketTask?
    private var hudURL: URL?
    private var jarvisHint: (host: String, hud: Int, camera: Int)?
    private var hintTask: URLSessionWebSocketTask?
    private var hintRetryAt = Date.distantPast
    private let lan: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 2.5
        c.waitsForConnectivity = false
        return URLSession(configuration: c)
    }()

    init() {
        cockpitHost = UserDefaults.standard.string(forKey: "cockpit_host") ?? "192.168.0.133"
        manualHost = UserDefaults.standard.string(forKey: "rover_manual_host") ?? ""
        selectedID = UserDefaults.standard.string(forKey: "rover_selected")
    }

    // MARK: Lifecycle (the Rovers screen runs this while it's on screen)

    func run() async {
        guard !running else { return }
        running = true
        defer { running = false; stopHUD(); hintTask?.cancel(); hintTask = nil }
        while !Task.isCancelled {
            if Date() >= nextPoll {
                nextPoll = Date().addingTimeInterval(1)
                await pollCockpit()
                if !cockpitOK { ensureJarvisHint(); addFallbackVehicles() }
                if selectedID == nil || selected == nil, let only = vehicles.first(where: \.here) ?? vehicles.first {
                    selectedID = only.id
                }
                ensureHUD()
                if let rev = (telemetry?["mission"] as? [String: Any])?["rev"] as? Int, rev != mission.rev, !missionDirty {
                    await loadMission()
                }
            }
            if let at = telemetryAt, Date().timeIntervalSince(at) > 3 { telemetry = nil }
            try? await Task.sleep(for: .milliseconds(250))
        }
    }

    // MARK: Cockpit

    private func pollCockpit() async {
        guard let url = URL(string: "http://\(cockpitHost):8200/status"), !cockpitHost.isEmpty else {
            cockpitOK = false
            return
        }
        do {
            let (data, _) = try await lan.data(from: url)
            guard let s = try JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw URLError(.cannotParseResponse) }
            cockpitOK = true
            cockpitNote = s["note"] as? String ?? ""
            settings = s["settings"] as? [String: Any] ?? [:]
            let list = (s["vehicles"] as? [[String: Any]] ?? []).compactMap(Self.vehicle)
            vehicles = merge(list)
            if let sel = s["selected"] as? String, !sel.isEmpty, sel != selectedID { select(local: sel) }
        } catch {
            cockpitOK = false
            cockpitNote = ""
            settings = [:]
        }
    }

    private static func vehicle(_ v: [String: Any]) -> Vehicle? {
        guard let id = v["id"] as? String, let host = v["host"] as? String else { return nil }
        var coord: CLLocationCoordinate2D?
        if let g = v["gps"] as? [Double], g.count == 2 { coord = CLLocationCoordinate2D(latitude: g[0], longitude: g[1]) }
        return Vehicle(id: id, name: v["name"] as? String ?? id, kind: v["kind"] as? String ?? "rover", host: host,
                       coordinate: coord, heading: v["hdg"] as? Double, live: v["live"] as? Bool ?? false,
                       armed: v["armed"] as? Bool ?? false, volts: v["volts"] as? Double,
                       drive: v["drive"] as? String ?? "tank", rtsp: v["rtsp"] as? String, here: v["here"] as? Bool ?? true)
    }

    /// Keeps ports learned elsewhere (the Jarvis hint) when the cockpit's list is refreshed.
    private func merge(_ fresh: [Vehicle]) -> [Vehicle] {
        fresh.map { v in
            var v = v
            if let old = vehicles.first(where: { $0.id == v.id }) { v.hudPort = old.hudPort; v.cameraPort = old.cameraPort }
            return v
        }
    }

    /// No cockpit: the address typed in Settings, then the rover's last report to Jarvis.
    private func addFallbackVehicles() {
        var list: [Vehicle] = []
        let manual = manualHost.trimmingCharacters(in: .whitespaces)
        if !manual.isEmpty {
            list.append(Vehicle(id: "manual", name: "Rover at \(manual)", kind: "rover", host: manual, live: false,
                                armed: false, drive: "tank", here: true))
        }
        if let hint = jarvisHint, hint.host != manual {
            var v = Vehicle(id: "jarvis", name: "Rover (via Jarvis)", kind: "rover", host: hint.host, live: false,
                            armed: false, drive: "tank", here: true)
            v.hudPort = hint.hud
            v.cameraPort = hint.camera
            list.append(v)
        }
        // Telemetry names the vehicle and gives its GPS: fill that in.
        if let t = telemetry, let i = list.firstIndex(where: { $0.id == selectedID }) {
            if let name = (t["vehicle"] as? [String: Any])?["name"] as? String { list[i].name = name }
            if let gps = (t["sensor"] as? [String: Any])?["gps"] as? [String: Any],
               let lat = gps["lat"] as? Double, let lon = gps["lon"] as? Double {
                list[i].coordinate = CLLocationCoordinate2D(latitude: lat, longitude: lon)
            }
            list[i].heading = (t["sensor"] as? [String: Any])?["hdg"] as? Double
            list[i].armed = (t["cockpit"] as? [String: Any])?["armed"] as? Bool ?? false
        }
        vehicles = list
    }

    func select(_ id: String) {
        select(local: id)
        guard cockpitOK else { return }
        Task {
            if let error = await postCockpit("/select", ["id": id]) { flash = error } else { flash = "The cockpit now drives \(selected?.name ?? id) (it disarmed to switch)." }
        }
    }

    private func select(local id: String) {
        guard id != selectedID else { return }
        selectedID = id
        UserDefaults.standard.set(id, forKey: "rover_selected")
        telemetry = nil
        mission = Mission()
        missionDirty = false
        ensureHUD()
    }

    func disarm() { Task { if let e = await postCockpit("/settings", ["disarm": true]) { flash = e } else { flash = "Disarmed." } } }
    func setLights(_ on: Bool) { Task { if let e = await postCockpit("/settings", ["lights": on]) { flash = e } } }
    func setCap(_ fraction: Double) { Task { if let e = await postCockpit("/settings", ["cap_frac": fraction]) { flash = e } } }
    func setExpo(_ value: Double) { Task { if let e = await postCockpit("/settings", ["expo": value]) { flash = e } } }
    func useDial(_ which: String) { Task { if let e = await postCockpit("/settings", ["dial": which]) { flash = e } } }

    /// nil on success, else what went wrong.
    private func postCockpit(_ path: String, _ body: [String: Any]) async -> String? {
        guard cockpitOK, let url = URL(string: "http://\(cockpitHost):8200\(path)") else { return "No cockpit on the Wi-Fi." }
        let r = await post(url, body: body, method: "POST")
        if r.ok { nextPoll = .distantPast; return nil }
        return "Cockpit: \(r.error)"
    }

    private func post(_ url: URL, body: [String: Any], method: String) async -> (ok: Bool, data: Data, error: String) {
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, response) = try await lan.data(for: req)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if (200..<300).contains(code) { return (true, data, "") }
            let msg = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String
            return (false, data, msg ?? "HTTP \(code)")
        } catch {
            return (false, Data(), error.localizedDescription)
        }
    }

    // MARK: Jarvis fallback (/api/headset/drive)

    private func ensureJarvisHint() {
        guard hintTask == nil, Date() >= hintRetryAt, let base = Settings.baseURL, let token = Settings.token,
              var parts = URLComponents(url: base.appending(path: "/api/headset/drive"), resolvingAgainstBaseURL: false)
        else { return }
        parts.scheme = parts.scheme == "https" ? "wss" : "ws"
        guard let url = parts.url else { return }
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let task = URLSession.shared.webSocketTask(with: req)
        hintTask = task
        hintRetryAt = Date().addingTimeInterval(10)
        task.resume()
        Task { await receiveHint(task) }
    }

    private func receiveHint(_ task: URLSessionWebSocketTask) async {
        while hintTask === task {
            guard let msg = try? await task.receive() else { break }
            guard case .string(let text) = msg,
                  let obj = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
                  let t = obj["telemetry"] as? [String: Any], let lan = t["lan"] as? String, !lan.isEmpty
            else { continue }
            let ports = t["ports"] as? [String: Any] ?? [:]
            jarvisHint = (lan, ports["hud"] as? Int ?? 8110, ports["camera"] as? Int ?? 8080)
        }
        if hintTask === task { hintTask = nil }
    }

    // MARK: HUD telemetry (ws://<vehicle>:8110/hud)

    private func ensureHUD() {
        guard let v = selected, let url = URL(string: "ws://\(v.host):\(v.hudPort)/hud") else {
            stopHUD()
            hudStatus = vehicles.isEmpty ? (cockpitOK ? "The cockpit hears no vehicles." : "No cockpit at \(cockpitHost), and no rover address.") : "Pick a vehicle."
            return
        }
        if hudURL == url, hud != nil { return }
        stopHUD()
        hudURL = url
        hudStatus = "Connecting to \(v.name)…"
        let task = lan.webSocketTask(with: url)
        hud = task
        task.resume()
        Task { await receiveHUD(task) }
    }

    private func stopHUD() {
        hud?.cancel(with: .goingAway, reason: nil)
        hud = nil
        hudURL = nil
    }

    private func receiveHUD(_ task: URLSessionWebSocketTask) async {
        while hud === task {
            do {
                let msg = try await task.receive()
                guard case .string(let text) = msg,
                      let obj = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] else { continue }
                if let t = obj["telemetry"] as? [String: Any] {
                    telemetry = t
                    telemetryAt = Date()
                    hudStatus = ""
                }
            } catch {
                break
            }
        }
        if hud === task {
            hud = nil
            hudStatus = "Lost \(selected?.name ?? "the vehicle"); retrying…"
            try? await Task.sleep(for: .seconds(2))
            hudURL = nil
            ensureHUD()
        }
    }

    // MARK: Missions (on the vehicle, :8110)

    private func missionURL(_ path: String = "/mission") -> URL? {
        guard let v = selected else { return nil }
        return URL(string: "http://\(v.host):\(v.hudPort)\(path)")
    }

    func loadMission() async {
        guard let url = missionURL() else { return }
        guard let (data, _) = try? await lan.data(from: url),
              let m = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        var out = Mission()
        out.name = m["name"] as? String ?? "Mission"
        out.mode = m["mode"] as? String ?? "guide"
        out.arriveM = m["arrive_m"] as? Double ?? 3
        out.active = m["active"] as? Bool ?? false
        out.idx = m["idx"] as? Int ?? 0
        out.rev = m["rev"] as? Int ?? 0
        out.waypoints = (m["waypoints"] as? [[String: Any]] ?? []).compactMap { w in
            guard let lat = w["lat"] as? Double, let lon = w["lon"] as? Double else { return nil }
            return Waypoint(coordinate: CLLocationCoordinate2D(latitude: lat, longitude: lon), name: w["name"] as? String ?? "")
        }
        mission = out
        missionDirty = false
    }

    func addWaypoint(_ c: CLLocationCoordinate2D) {
        mission.waypoints.append(Waypoint(coordinate: c, name: "WP\(mission.waypoints.count + 1)"))
        missionDirty = true
    }

    func removeWaypoint(_ id: UUID) {
        mission.waypoints.removeAll { $0.id == id }
        missionDirty = true
    }

    func saveMission() async {
        guard let url = missionURL() else { return }
        let body: [String: Any] = [
            "name": mission.name, "mode": mission.mode, "arrive_m": mission.arriveM,
            "waypoints": mission.waypoints.map { ["lat": $0.coordinate.latitude, "lon": $0.coordinate.longitude, "name": $0.name] },
        ]
        let r = await post(url, body: body, method: "PUT")
        if r.ok {
            missionDirty = false
            flash = "Mission sent to \(selected?.name ?? "the vehicle")."
            await loadMission()
        } else {
            flash = "Couldn't save the mission: \(r.error)"
        }
    }

    func setMissionActive(_ active: Bool) async {
        guard let url = missionURL("/mission/active") else { return }
        let r = await post(url, body: ["active": active], method: "POST")
        if r.ok { await loadMission() } else { flash = "Mission: \(r.error)" }
    }

    // MARK: Video

    func videoURL(for v: Vehicle) -> URL? {
        if let rtsp = v.rtsp, !rtsp.isEmpty {
            guard cockpitOK, let id = v.id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) else { return nil }
            return URL(string: "http://\(cockpitHost):8210/cam/\(id)/stream")
        }
        return URL(string: "http://\(v.host):\(v.cameraPort)/stream")
    }
}

/// Reads "sensor.gps.sats"-style paths out of decoded JSON.
func jsonValue(_ root: [String: Any]?, _ path: String) -> Any? {
    var node: Any? = root
    for key in path.split(separator: ".") {
        node = (node as? [String: Any])?[String(key)]
    }
    return node is NSNull ? nil : node
}

func jsonNumber(_ root: [String: Any]?, _ path: String) -> Double? {
    switch jsonValue(root, path) {
    case let d as Double: return d
    case let i as Int: return Double(i)
    case let n as NSNumber: return n.doubleValue
    default: return nil
    }
}
