import MapKit
import SwiftUI

/// The iPad's Rovers screen: every vehicle the cockpit hears, the selected one's camera and HUD
/// telemetry, a map with the fleet, missions and LiDAR scan footprints, and the cockpit's settings.
/// Everything comes straight from the field LAN (FleetModel); driving stays on the cockpit's sticks.
struct RoversView: View {
    @StateObject private var fleet = FleetModel()
    @StateObject private var maps = ScanMapLibrary()
    @State private var showSettings = false
    @State private var showMaps = false

    var body: some View {
        NavigationStack {
            GeometryReader { geo in
                let wide = geo.size.width > geo.size.height
                Group {
                    if wide {
                        HStack(spacing: 12) {
                            FleetPanel(fleet: fleet).frame(width: 300)
                            VStack(spacing: 12) {
                                HStack(spacing: 12) {
                                    CameraPanel(fleet: fleet)
                                    MissionMap(fleet: fleet, maps: maps)
                                }
                                TelemetryPanel(fleet: fleet).frame(height: 230)
                            }
                        }
                    } else {
                        VStack(spacing: 12) {
                            HStack(spacing: 12) {
                                FleetPanel(fleet: fleet).frame(width: 300)
                                CameraPanel(fleet: fleet)
                            }
                            .frame(height: geo.size.height * 0.36)
                            MissionMap(fleet: fleet, maps: maps)
                            TelemetryPanel(fleet: fleet).frame(height: 230)
                        }
                    }
                }
                .padding(12)
            }
            .navigationTitle(fleet.selected?.name ?? "Rovers")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Label(fleet.cockpitOK ? "Cockpit" : "No cockpit",
                          systemImage: fleet.cockpitOK ? "gamecontroller.fill" : "gamecontroller")
                        .labelStyle(.titleAndIcon)
                        .foregroundStyle(fleet.cockpitOK ? .green : .secondary)
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button { showMaps = true } label: { Label("LiDAR maps", systemImage: "square.grid.3x3.topleft.filled") }
                    Button { showSettings = true } label: { Label("Settings", systemImage: "gearshape") }
                }
            }
            .overlay(alignment: .bottom) {
                if let flash = fleet.flash {
                    Text(flash)
                        .padding(.horizontal, 14).padding(.vertical, 8)
                        .background(.thinMaterial, in: Capsule())
                        .padding(.bottom, 16)
                        .task {
                            try? await Task.sleep(for: .seconds(4))
                            fleet.flash = nil
                        }
                }
            }
            .sheet(isPresented: $showSettings) { FleetSettings(fleet: fleet) }
            .sheet(isPresented: $showMaps) { ScanMapsList(library: maps) }
            .task { await maps.refresh() }
            .task { await fleet.run() }
        }
    }
}

// MARK: - Vehicles and cockpit

private struct FleetPanel: View {
    @ObservedObject var fleet: FleetModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("VEHICLES").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            ScrollView {
                VStack(spacing: 6) {
                    if fleet.vehicles.isEmpty {
                        Text(fleet.hudStatus).font(.footnote).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    ForEach(fleet.vehicles) { v in
                        Button { fleet.select(v.id) } label: { VehicleRow(v: v, selected: v.id == fleet.selectedID) }
                            .buttonStyle(.plain)
                    }
                }
            }
            Divider()
            CockpitControls(fleet: fleet)
        }
        .padding(12)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 14))
    }
}

private struct VehicleRow: View {
    let v: FleetModel.Vehicle
    let selected: Bool

    var body: some View {
        HStack(spacing: 10) {
            Circle().fill(v.here ? .green : .gray).frame(width: 8, height: 8)
            VStack(alignment: .leading, spacing: 2) {
                Text(v.name).font(.subheadline.weight(.semibold))
                Text([v.drive == "steer" ? "1 stick" : "tank", v.host,
                      v.volts.map { String(format: "%.1f V", $0) }].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption2).foregroundStyle(.secondary)
            }
            Spacer()
            if v.armed {
                Text("ARMED").font(.caption2.weight(.bold)).padding(.horizontal, 6).padding(.vertical, 2)
                    .background(.red, in: Capsule())
            }
        }
        .padding(8)
        .background(selected ? Color.accentColor.opacity(0.25) : Color.clear, in: RoundedRectangle(cornerRadius: 8))
        .contentShape(Rectangle())
    }
}

private struct CockpitControls: View {
    @ObservedObject var fleet: FleetModel
    @State private var cap = 0.5
    @State private var expo = 0.3
    @State private var editingCap = false
    @State private var editingExpo = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if fleet.cockpitOK {
                HStack {
                    Text(fleet.cockpitArmed ? "ARMED" : "SAFE")
                        .font(.headline.weight(.heavy))
                        .foregroundStyle(fleet.cockpitArmed ? .red : .green)
                    Spacer()
                    Button(role: .destructive) { fleet.disarm() } label: { Label("Disarm", systemImage: "hand.raised.fill") }
                        .buttonStyle(.borderedProminent).tint(.red)
                        .disabled(!fleet.cockpitArmed)
                }
                Toggle("Lights", isOn: Binding(get: { fleet.settings["lights"] as? Bool ?? false }, set: { fleet.setLights($0) }))
                settingSlider("Max speed", value: $cap, editing: $editingCap, range: 0.2...1, source: fleet.settings["cap_src"] as? String,
                              suffix: (fleet.settings["cap"] as? Double).map { String(format: " (%.0f%% of full)", $0 * 100) } ?? "") {
                    fleet.setCap($0)
                } dial: { fleet.useDial("cap") }
                settingSlider("Expo", value: $expo, editing: $editingExpo, range: 0...1, source: fleet.settings["expo_src"] as? String, suffix: "") {
                    fleet.setExpo($0)
                } dial: { fleet.useDial("expo") }
                if !fleet.cockpitNote.isEmpty { Text(fleet.cockpitNote).font(.caption).foregroundStyle(.secondary) }
                Text("Arming and driving stay on the cockpit's sticks or pad.").font(.caption2).foregroundStyle(.secondary)
            } else {
                Text("No cockpit at \(fleet.cockpitHost). Showing what the vehicle sends; settings and vehicle switching need the cockpit.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .onChange(of: fleet.settings["cap_frac"] as? Double) { _, v in if let v, !editingCap { cap = v } }
        .onChange(of: fleet.settings["expo"] as? Double) { _, v in if let v, !editingExpo { expo = v } }
    }

    private func settingSlider(_ title: String, value: Binding<Double>, editing: Binding<Bool>, range: ClosedRange<Double>,
                               source: String?, suffix: String, set: @escaping (Double) -> Void,
                               dial: @escaping () -> Void) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Text("\(title) \(Int(value.wrappedValue * 100))%\(suffix)").font(.caption)
                Spacer()
                if source == "menu" { Button("Use dial", action: dial).font(.caption2) }
                else if source != nil { Text("dial").font(.caption2).foregroundStyle(.secondary) }
            }
            Slider(value: value, in: range) { isEditing in
                editing.wrappedValue = isEditing
                if !isEditing { set(value.wrappedValue) }
            }
        }
    }
}

// MARK: - Camera

private struct CameraPanel: View {
    @ObservedObject var fleet: FleetModel

    var body: some View {
        MjpegView(url: fleet.selected.flatMap(fleet.videoURL))
            .clipShape(RoundedRectangle(cornerRadius: 14))
            .overlay(alignment: .topLeading) {
                if let v = fleet.selected {
                    Text("\(v.name) camera").font(.caption.weight(.semibold))
                        .padding(6).background(.black.opacity(0.5), in: RoundedRectangle(cornerRadius: 6)).padding(8)
                }
            }
    }
}

// MARK: - Map and missions

private struct MissionMap: View {
    @ObservedObject var fleet: FleetModel
    @ObservedObject var maps: ScanMapLibrary
    @State private var position: MapCameraPosition = .userLocation(fallback: .automatic)
    @State private var editing = false
    @State private var follow = true

    var body: some View {
        MapReader { proxy in
            Map(position: $position) {
                UserAnnotation()
                ForEach(maps.maps) { m in
                    if let corners = m.footprint {
                        MapPolygon(coordinates: corners)
                            .foregroundStyle(.cyan.opacity(0.12))
                            .stroke(.cyan, lineWidth: 1)
                        Annotation(m.name, coordinate: corners[3], anchor: .bottomLeading) {
                            Image(systemName: "square.grid.3x3.topleft.filled").font(.caption2).foregroundStyle(.cyan)
                        }
                    }
                }
                if fleet.mission.waypoints.count > 1 {
                    MapPolyline(coordinates: fleet.mission.waypoints.map(\.coordinate))
                        .stroke(.orange, style: StrokeStyle(lineWidth: 3, dash: [8, 6]))
                }
                ForEach(Array(fleet.mission.waypoints.enumerated()), id: \.element.id) { i, w in
                    Annotation(w.name, coordinate: w.coordinate) {
                        Text("\(i + 1)")
                            .font(.caption.weight(.bold))
                            .frame(width: 24, height: 24)
                            .background(i == fleet.mission.idx && fleet.mission.active ? .green : .orange, in: Circle())
                            .onTapGesture { if editing { fleet.removeWaypoint(w.id) } }
                    }
                }
                ForEach(fleet.vehicles) { v in
                    if let c = v.coordinate {
                        Annotation(v.name, coordinate: c) {
                            Image(systemName: "location.north.fill")
                                .font(.title3)
                                .rotationEffect(.degrees(v.heading ?? 0))
                                .foregroundStyle(v.id == fleet.selectedID ? .cyan : .white)
                                .shadow(radius: 2)
                        }
                    }
                }
            }
            .mapStyle(.hybrid(elevation: .flat))
            .onTapGesture { point in
                guard editing, let c = proxy.convert(point, from: .local) else { return }
                fleet.addWaypoint(c)
            }
            .onMapCameraChange { ctx in
                // A pan by hand stops following.
                if follow, let c = fleet.selected?.coordinate,
                   CLLocation(latitude: c.latitude, longitude: c.longitude)
                    .distance(from: CLLocation(latitude: ctx.region.center.latitude, longitude: ctx.region.center.longitude)) > 40 {
                    follow = false
                }
            }
            .onChange(of: fleet.selected?.coordinate?.latitude) { _, _ in
                if follow, let c = fleet.selected?.coordinate {
                    withAnimation { position = .camera(MapCamera(centerCoordinate: c, distance: 250)) }
                }
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 14))
        .overlay(alignment: .topTrailing) {
            VStack(spacing: 8) {
                Button { follow = true
                    if let c = fleet.selected?.coordinate { position = .camera(MapCamera(centerCoordinate: c, distance: 250)) }
                } label: { Image(systemName: follow ? "scope" : "location") }
                    .buttonStyle(.borderedProminent).tint(follow ? .cyan : .gray)
            }
            .padding(8)
        }
        .overlay(alignment: .bottom) { missionBar }
    }

    private var missionBar: some View {
        let m = fleet.mission
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(m.waypoints.isEmpty ? "No mission" : "\(m.name): \(m.waypoints.count) waypoints")
                    .font(.subheadline.weight(.semibold))
                if m.active { Text("ACTIVE · WP \(m.idx + 1)").font(.caption.weight(.bold)).foregroundStyle(.green) }
                if fleet.missionDirty { Text("not sent").font(.caption).foregroundStyle(.orange) }
                Spacer()
                Toggle(isOn: $editing) { Label("Edit", systemImage: "mappin.and.ellipse") }
                    .toggleStyle(.button)
            }
            if editing {
                Text("Tap the map to add a waypoint; tap a numbered pin to remove it.").font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                if fleet.missionDirty {
                    Button("Send to rover") { Task { await fleet.saveMission(); editing = false } }
                        .buttonStyle(.borderedProminent)
                    Button("Discard") { Task { await fleet.loadMission() } }
                }
                if !m.waypoints.isEmpty && !fleet.missionDirty {
                    Button(m.active ? "Stop guiding" : "Start guiding") { Task { await fleet.setMissionActive(!m.active) } }
                        .buttonStyle(.bordered)
                }
                if editing && !m.waypoints.isEmpty {
                    Button("Clear", role: .destructive) {
                        fleet.mission.waypoints.removeAll()
                        fleet.missionDirty = true
                    }
                }
            }
            .disabled(fleet.selected == nil)
        }
        .padding(10)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
        .padding(8)
    }
}

// MARK: - Telemetry

private struct TelemetryPanel: View {
    @ObservedObject var fleet: FleetModel

    var body: some View {
        let t = fleet.telemetry
        HStack(alignment: .top, spacing: 12) {
            if t == nil {
                Text(fleet.hudStatus.isEmpty ? "No telemetry." : fleet.hudStatus)
                    .foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ThrottleBars(t: t)
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 6) {
                    GridRow {
                        Readout("State", jsonValue(t, "cockpit.armed") as? Bool == true ? "ARMED" : "SAFE",
                                bad: jsonValue(t, "cockpit.armed") as? Bool == true)
                        Readout("Dead-man", jsonValue(t, "cockpit.dm") as? Bool == true ? "held" : "released")
                        Readout("Cockpit link", (jsonValue(t, "cockpit.ok") as? Bool == true)
                                ? fmt(jsonNumber(t, "cockpit.age_ms"), "%.0f ms") : "none",
                                bad: jsonValue(t, "cockpit.ok") as? Bool != true)
                        Readout("Drive board", jsonValue(t, "drive.online") as? Bool == true ? "online" : "OFFLINE",
                                bad: jsonValue(t, "drive.online") as? Bool != true)
                    }
                    GridRow {
                        Readout("Speed", fmt(jsonNumber(t, "sensor.gps.kmh"), "%.1f km/h"))
                        Readout("Heading", fmt(jsonNumber(t, "sensor.hdg"), "%.0f°"))
                        Readout("GPS", gps(t))
                        Readout("Pitch / roll", "\(fmt(jsonNumber(t, "sensor.pitch"), "%.0f°")) / \(fmt(jsonNumber(t, "sensor.roll"), "%.0f°"))")
                    }
                    GridRow {
                        Readout("Front", cm(jsonNumber(t, "sensor.front.cm")), bad: (jsonNumber(t, "sensor.front.cm") ?? 999) < 40)
                        Readout("Down", cm(jsonNumber(t, "sensor.down.cm")))
                        Readout("Pings L / R", "\(cm(jsonNumber(t, "sensor.ping.l"))) / \(cm(jsonNumber(t, "sensor.ping.r")))")
                        Readout("Pi", "\(fmt(jsonNumber(t, "pi.temp_c"), "%.0f °C")) · \(fmt(jsonNumber(t, "pi.wifi_dbm"), "%.0f dBm"))")
                    }
                    GridRow {
                        Readout("Mission", missionText(t))
                        Readout("Cap", fmt(jsonNumber(t, "cockpit.cap").map { $0 * 100 }, "%.0f%%"))
                        Readout("Lights", jsonValue(t, "cockpit.lights") as? Bool == true ? "on" : "off")
                        Readout("Sticks", (jsonValue(t, "cockpit.sticks") as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "none")
                    }
                }
                Spacer(minLength: 0)
                if let sectors = jsonValue(t, "lidar.sectors") as? [Any] {
                    LidarRing(sectors: sectors.map { ($0 as? NSNumber)?.doubleValue }).frame(width: 190)
                }
            }
        }
        .padding(12)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 14))
    }

    private func fmt(_ v: Double?, _ f: String) -> String { v.map { String(format: f, $0) } ?? "–" }
    private func cm(_ v: Double?) -> String { guard let v, v >= 0 else { return "–" }; return String(format: "%.0f cm", v) }

    private func gps(_ t: [String: Any]?) -> String {
        guard let fix = jsonNumber(t, "sensor.gps.fix"), fix > 0 else { return "no fix" }
        return "\(fmt(jsonNumber(t, "sensor.gps.sats"), "%.0f sats")) · HDOP \(fmt(jsonNumber(t, "sensor.gps.hdop"), "%.1f"))"
    }

    private func missionText(_ t: [String: Any]?) -> String {
        guard jsonValue(t, "mission.active") as? Bool == true else { return "off" }
        if jsonValue(t, "mission.done") as? Bool == true { return "arrived" }
        let wp = (jsonNumber(t, "mission.idx") ?? 0) + 1
        let turn = jsonNumber(t, "mission.turn").map { $0 > 0 ? String(format: "→ %.0f°", $0) : String(format: "← %.0f°", -$0) } ?? ""
        return "WP \(Int(wp)) · \(fmt(jsonNumber(t, "mission.dist_m"), "%.0f m")) \(turn)"
    }
}

private struct Readout: View {
    let label: String
    let value: String
    var bad = false
    init(_ label: String, _ value: String, bad: Bool = false) { self.label = label; self.value = value; self.bad = bad }

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label.uppercased()).font(.caption2).foregroundStyle(.secondary)
            Text(value).font(.callout.monospacedDigit().weight(.semibold)).foregroundStyle(bad ? .red : .primary)
        }
    }
}

/// Left and right track (or throttle / steering) commands against the speed cap.
private struct ThrottleBars: View {
    let t: [String: Any]?

    var body: some View {
        let cap = jsonNumber(t, "cockpit.cap") ?? 0.3
        HStack(spacing: 10) {
            bar("L", jsonNumber(t, "cockpit.l") ?? 0, cap)
            bar("R", jsonNumber(t, "cockpit.r") ?? 0, cap)
        }
        .frame(width: 70)
    }

    private func bar(_ name: String, _ v: Double, _ cap: Double) -> some View {
        VStack(spacing: 4) {
            GeometryReader { g in
                let h = g.size.height / 2
                ZStack {
                    RoundedRectangle(cornerRadius: 4).fill(.black.opacity(0.4))
                    Rectangle().fill(.secondary).frame(height: 1)
                    Rectangle().fill(v >= 0 ? Color.green : .orange)
                        .frame(height: h * min(1, abs(v)))
                        .offset(y: v >= 0 ? -h * min(1, abs(v)) / 2 : h * min(1, abs(v)) / 2)
                    ForEach([-cap, cap], id: \.self) { c in
                        Rectangle().fill(.red).frame(height: 2).offset(y: -h * min(1, c))
                    }
                }
            }
            Text(name).font(.caption2.weight(.bold))
            Text(String(format: "%.0f%%", v * 100)).font(.caption2.monospacedDigit())
        }
    }
}

/// The Summit's 360 lidar: 36 sectors of 10°, nearest return in cm, 0° = straight ahead, clockwise.
private struct LidarRing: View {
    let sectors: [Double?]

    var body: some View {
        Canvas { ctx, size in
            let c = CGPoint(x: size.width / 2, y: size.height / 2)
            let r = min(size.width, size.height) / 2 - 4
            let maxCM = 400.0
            for (i, d) in sectors.enumerated() {
                let a0 = Angle.degrees(Double(i) * 10 - 90 - 5), a1 = Angle.degrees(Double(i) * 10 - 90 + 5)
                var wedge = Path()
                let reach = d.map { r * min(1, $0 / maxCM) } ?? r
                wedge.move(to: c)
                wedge.addArc(center: c, radius: reach, startAngle: a0, endAngle: a1, clockwise: false)
                wedge.closeSubpath()
                let color: Color = d == nil ? .gray.opacity(0.15) : (d! < 50 ? .red : d! < 120 ? .orange : .green)
                ctx.fill(wedge, with: .color(color.opacity(d == nil ? 1 : 0.6)))
            }
            for ring in [100.0, 200, 300, 400] {
                let rr = r * ring / maxCM
                ctx.stroke(Path(ellipseIn: CGRect(x: c.x - rr, y: c.y - rr, width: rr * 2, height: rr * 2)),
                           with: .color(.white.opacity(0.15)))
            }
            ctx.fill(Path(CGRect(x: c.x - 3, y: c.y - 6, width: 6, height: 12)), with: .color(.cyan))
        }
        .overlay(alignment: .top) { Text("LIDAR · 1 m rings").font(.caption2).foregroundStyle(.secondary) }
    }
}

// MARK: - Settings

private struct FleetSettings: View {
    @ObservedObject var fleet: FleetModel
    @Environment(\.dismiss) private var dismiss
    @State private var cockpit = ""
    @State private var manual = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("192.168.0.133", text: $cockpit).keyboardType(.URL).autocorrectionDisabled().textInputAutocapitalization(.never)
                } header: { Text("Cockpit Pi address") } footer: {
                    Text("jarvisCockPit on the field Wi-Fi (or its Tailscale address, 100.102.93.79). The iPad reads the vehicle list and settings from it on port 8200.")
                }
                Section {
                    TextField("Optional", text: $manual).keyboardType(.URL).autocorrectionDisabled().textInputAutocapitalization(.never)
                } header: { Text("Rover address without a cockpit") } footer: {
                    Text("Used only when no cockpit answers. Jarvis also passes on the address the rover last reported.")
                }
            }
            .navigationTitle("Rover settings")
            .toolbar {
                Button("Done") {
                    fleet.cockpitHost = cockpit.trimmingCharacters(in: .whitespaces)
                    fleet.manualHost = manual.trimmingCharacters(in: .whitespaces)
                    dismiss()
                }
            }
            .onAppear { cockpit = fleet.cockpitHost; manual = fleet.manualHost }
        }
    }
}
