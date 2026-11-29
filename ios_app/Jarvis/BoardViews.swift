import SwiftUI

/// Board data shared by the Today and Home tabs, refreshed together.
@MainActor
final class BoardModel: ObservableObject {
    @Published var board: Board?
    @Published var error: String?
    @Published var flash: String?

    func refresh() async {
        do {
            board = try await API.get("/api/headset/board")
            error = nil
        } catch {
            print("[board] \(error)")
            self.error = error.localizedDescription
        }
    }

    func toggle(_ tile: Board.Tile) async {
        guard let id = tile.entity_id, let domain = tile.domain else { return }
        let service = domain == "scene" ? "turn_on" : "toggle"
        await control(["entity_id": id, "service": service], done: nil)
    }

    func roomOff(_ room: Board.Room) async {
        guard let name = room.name else { return }
        await control(["room_off": name], done: "\(name) off")
    }

    private func control(_ body: [String: Any], done: String?) async {
        do {
            try await API.post("/api/headset/home/control", body)
            flash = done
        } catch {
            flash = error.localizedDescription
        }
        await refresh()
    }
}

// MARK: today

struct TodayView: View {
    @EnvironmentObject var boardModel: BoardModel

    var body: some View {
        NavigationStack {
            List {
                if let error = boardModel.error {
                    Text(error).foregroundStyle(.orange)
                }
                if let info = boardModel.board?.info {
                    Section {
                        if let w = info.weather {
                            HStack {
                                Image(systemName: "thermometer.medium")
                                Text("\(w.temp?.description ?? "–")\(w.unit ?? "°")  \(w.condition ?? "")")
                                Spacer()
                                Text("H \(w.high?.description ?? "–")  L \(w.low?.description ?? "–")")
                                    .foregroundStyle(.secondary)
                            }
                        }
                        if let next = info.next, let title = next.title {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Next: \(title)").font(.headline)
                                Text([next.when, next.detail].compactMap { $0 }.filter { !$0.isEmpty }
                                    .joined(separator: " · "))
                                    .font(.subheadline).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
                let needs = boardModel.board?.needs ?? []
                if !needs.isEmpty {
                    Section("Needs you") {
                        ForEach(needs) { need in
                            DisclosureGroup {
                                Text(need.why ?? "").font(.subheadline)
                                if let from = need.from, !from.isEmpty {
                                    Text("From \(from)\(need.project.map { " · \($0)" } ?? "")")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            } label: {
                                Text(need.title ?? "")
                            }
                        }
                    }
                }
                let agenda = boardModel.board?.agenda ?? []
                ForEach(groupedByDay(agenda), id: \.0) { day, entries in
                    Section(dayTitle(day)) {
                        ForEach(entries) { e in
                            HStack(alignment: .firstTextBaseline) {
                                Text(e.time?.isEmpty == false ? e.time! : "–")
                                    .font(.subheadline.monospacedDigit())
                                    .foregroundStyle(.secondary)
                                    .frame(width: 64, alignment: .leading)
                                Text(e.title ?? "")
                                    .foregroundStyle(e.urgent == true ? .orange : .primary)
                                Spacer()
                                if let amount = e.amount?.description, !amount.isEmpty {
                                    Text(amount.hasPrefix("$") ? amount : "$\(amount)").foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
                let readouts = boardModel.board?.readouts ?? []
                if !readouts.isEmpty {
                    Section("At a glance") {
                        ForEach(readouts) { r in
                            HStack {
                                Text(r.label ?? "")
                                Spacer()
                                VStack(alignment: .trailing) {
                                    Text(r.value ?? "").font(.headline)
                                    if let sub = r.sub, !sub.isEmpty {
                                        Text(sub).font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            .navigationTitle("Today")
            .refreshable { await boardModel.refresh() }
            .overlay {
                if boardModel.board == nil && boardModel.error == nil { ProgressView() }
            }
        }
    }

    private func groupedByDay(_ entries: [Board.AgendaEntry]) -> [(String, [Board.AgendaEntry])] {
        var order: [String] = []
        var groups: [String: [Board.AgendaEntry]] = [:]
        for e in entries {
            let day = e.date ?? ""
            if groups[day] == nil { order.append(day) }
            groups[day, default: []].append(e)
        }
        return order.map { ($0, groups[$0]!) }
    }

    private func dayTitle(_ iso: String) -> String {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        guard let date = f.date(from: iso) else { return iso.isEmpty ? "Agenda" : iso }
        if Calendar.current.isDateInToday(date) { return "Today" }
        if Calendar.current.isDateInTomorrow(date) { return "Tomorrow" }
        return date.formatted(.dateTime.weekday(.wide).month().day())
    }
}

// MARK: home

struct HomeView: View {
    @EnvironmentObject var boardModel: BoardModel

    var body: some View {
        NavigationStack {
            List {
                if let error = boardModel.error {
                    Text(error).foregroundStyle(.orange)
                }
                ForEach(boardModel.board?.home ?? []) { room in
                    Section {
                        ForEach(room.tiles ?? []) { tile in
                            Button {
                                Task { await boardModel.toggle(tile) }
                            } label: {
                                HStack {
                                    Image(systemName: icon(tile))
                                        .foregroundStyle(tile.on == true ? .yellow : .secondary)
                                        .frame(width: 28)
                                    Text(tile.name ?? tile.entity_id ?? "")
                                        .foregroundStyle(tile.available == false ? .secondary : .primary)
                                    Spacer()
                                    if tile.available == false {
                                        Text("unavailable").font(.caption).foregroundStyle(.secondary)
                                    } else if tile.domain != "scene" {
                                        Text(tile.on == true ? "On" : "Off").foregroundStyle(.secondary)
                                    }
                                }
                            }
                            .disabled(tile.available == false)
                        }
                    } header: {
                        HStack {
                            Text(room.name ?? "")
                            Spacer()
                            if (room.on ?? 0) > 0 {
                                Button("All off") { Task { await boardModel.roomOff(room) } }
                                    .font(.caption.weight(.semibold))
                            }
                        }
                    }
                }
            }
            .navigationTitle("Home")
            .refreshable { await boardModel.refresh() }
            .overlay {
                if boardModel.board == nil && boardModel.error == nil { ProgressView() }
            }
            .overlay(alignment: .bottom) {
                if let flash = boardModel.flash {
                    Text(flash)
                        .padding(.horizontal, 14).padding(.vertical, 8)
                        .background(.thinMaterial, in: Capsule())
                        .padding(.bottom, 12)
                        .task {
                            try? await Task.sleep(for: .seconds(3))
                            boardModel.flash = nil
                        }
                }
            }
        }
    }

    private func icon(_ tile: Board.Tile) -> String {
        switch tile.domain {
        case "light": return tile.on == true ? "lightbulb.fill" : "lightbulb"
        case "fan": return "fan"
        case "scene": return "sparkles"
        case "media_player": return "hifispeaker"
        default: return "power"
        }
    }
}

// MARK: printers

struct PrintersView: View {
    @State private var printers: [Printer]?
    @State private var error: String?
    @State private var confirmCancel: Printer?
    @State private var flash: String?

    var body: some View {
        NavigationStack {
            List {
                if let error { Text(error).foregroundStyle(.orange) }
                ForEach(printers ?? []) { p in
                    PrinterRow(printer: p) { action in
                        if action == "cancel" { confirmCancel = p } else { Task { await act(p, action) } }
                    }
                }
            }
            .navigationTitle("Printers")
            .refreshable { await refresh() }
            .overlay { if printers == nil && error == nil { ProgressView() } }
            .overlay(alignment: .bottom) {
                if let flash {
                    Text(flash)
                        .padding(.horizontal, 14).padding(.vertical, 8)
                        .background(.thinMaterial, in: Capsule())
                        .padding(.bottom, 12)
                        .task {
                            try? await Task.sleep(for: .seconds(3))
                            self.flash = nil
                        }
                }
            }
            .confirmationDialog("Cancel the print on \(confirmCancel?.name ?? "")?",
                                isPresented: Binding(get: { confirmCancel != nil },
                                                     set: { if !$0 { confirmCancel = nil } }),
                                titleVisibility: .visible) {
                Button("Cancel print", role: .destructive) {
                    if let p = confirmCancel { Task { await act(p, "cancel") } }
                }
                Button("Keep printing", role: .cancel) {}
            }
            .task {
                // Every 30 s while the tab is showing, like the glasses.
                while !Task.isCancelled {
                    await refresh()
                    try? await Task.sleep(for: .seconds(30))
                }
            }
        }
    }

    private func refresh() async {
        do {
            printers = try await API.get("/api/printers", as: Fleet.self).printers
            error = nil
        } catch {
            print("[printers] \(error)")
            self.error = error.localizedDescription
        }
    }

    private func act(_ p: Printer, _ action: String) async {
        let path = "/api/printers/\(p.name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? p.name)/action"
        do {
            try await API.post(path, ["action": action])
            flash = "\(p.name): \(action) sent"
        } catch {
            flash = error.localizedDescription
        }
        await refresh()
    }
}

struct PrinterRow: View {
    let printer: Printer
    let act: (String) -> Void
    @State private var showCamera = false

    private var stateColor: Color {
        switch printer.state {
        case "printing": return .green
        case "paused": return .yellow
        case "error": return .red
        case "offline": return .secondary
        default: return .primary
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(printer.name).font(.headline)
                if let loc = printer.location, !loc.isEmpty {
                    Text(loc).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Text(printer.state ?? "?").foregroundStyle(stateColor)
            }
            if let job = printer.job?.name ?? printer.file, printer.state != "idle", printer.state != "offline" {
                Text(job).font(.subheadline).lineLimit(1)
            }
            if let progress = printer.progress, printer.state == "printing" || printer.state == "paused" {
                ProgressView(value: min(progress, 100), total: 100)
                Text(details).font(.caption).foregroundStyle(.secondary)
            } else if printer.state != "offline" {
                Text(temps).font(.caption).foregroundStyle(.secondary)
            }
            HStack(spacing: 12) {
                if printer.state == "printing" {
                    Button("Pause") { act("pause") }
                }
                if printer.state == "paused" {
                    Button("Resume") { act("resume") }
                }
                if printer.state == "printing" || printer.state == "paused" {
                    Button("Cancel", role: .destructive) { act("cancel") }
                }
                Spacer()
                if printer.camera == true {
                    Button { showCamera = true } label: { Image(systemName: "camera") }
                }
            }
            .buttonStyle(.bordered)
            .font(.caption)
        }
        .padding(.vertical, 4)
        .sheet(isPresented: $showCamera) {
            NavigationStack {
                AsyncImage(url: API.mediaURL("/api/printers/\(printer.name)/snapshot")) { image in
                    image.resizable().scaledToFit()
                } placeholder: { ProgressView() }
                .navigationTitle(printer.name)
                .navigationBarTitleDisplayMode(.inline)
            }
            .presentationDetents([.medium, .large])
        }
    }

    private var details: String {
        var bits: [String] = []
        if let p = printer.progress { bits.append("\(Int(p))%") }
        if let m = printer.remaining_min { bits.append(m >= 60 ? "\(m / 60)h \(m % 60)m left" : "\(m) min left") }
        if let l = printer.layer { bits.append("layer \(l)\(printer.layers.map { "/\($0)" } ?? "")") }
        bits.append(temps)
        return bits.joined(separator: " · ")
    }

    private var temps: String {
        let n = printer.nozzle.map { "nozzle \($0.temp ?? 0)°" } ?? ""
        let b = printer.bed.map { "bed \($0.temp ?? 0)°" } ?? ""
        return [n, b].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}
