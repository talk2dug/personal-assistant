import SceneKit
import SwiftUI

/// The iPad's print and 3D studio: object scans, his model library and Jarvis's designs in a 3D
/// viewer on a print bed; "Print" puts the model in the farm's queue (routes/print_jobs.py), which
/// starts it when a printer with a clear bed is free; and the printer wall with live cameras.
struct StudioItem: Identifiable, Hashable {
    enum Kind: String { case scan, library, design }
    let id: String
    let kind: Kind
    let name: String
    let detail: String
    /// What /api/headset/print takes: lib-<n>, design:<id>, scan:<id>. nil = not printable yet.
    var printSource: String?
    var glbPath: String?
    var localUSDZ: URL?
    var localScanID: String?
    var sizeMM: [Double]?
}

struct PrintJob: Decodable, Identifiable {
    let id: Int
    let name: String
    let status: String
    let printer: String?
    let material: String?
    let quality: String?
    let copies: Int?
    let step: String?
    let est_min: Int?
    let error: String?
}

@MainActor
final class StudioModel: ObservableObject {
    enum Shelf: String, CaseIterable { case scans = "Scans", library = "Library" }

    @Published var shelf: Shelf = .scans
    @Published var query = ""
    @Published private(set) var scans: [StudioItem] = []
    @Published private(set) var library: [StudioItem] = []
    @Published private(set) var libraryNote = ""
    @Published var selected: StudioItem?
    @Published private(set) var node: SCNNode?
    @Published private(set) var viewerStatus = "Pick a model."
    @Published private(set) var printers: [Printer] = []
    @Published private(set) var materials: [String] = []
    @Published private(set) var jobs: [PrintJob] = []
    @Published var flash: String?

    var items: [StudioItem] { shelf == .scans ? scans : library }

    // MARK: Shelves

    func loadScans() async {
        let store = ScanStore.shared
        store.load()
        var out: [StudioItem] = store.scans.filter { $0.kind == .object && $0.files.contains("model.usdz") }.map { s in
            StudioItem(id: "local-\(s.id)", kind: .scan, name: s.name, detail: "on this iPad · " + s.created.formatted(date: .abbreviated, time: .omitted),
                       printSource: s.uploaded.map { "scan:\($0)" }, localUSDZ: store.file("model.usdz", of: s),
                       localScanID: s.id, sizeMM: s.sizeMM?.map(Double.init))
        }
        let mine = Set(store.scans.compactMap(\.uploaded))
        if let list = try? await API.get("/api/headset/scans?kind=object", as: RemoteScans.self) {
            for s in list.scans where !mine.contains(s.id) && s.files.contains(where: { $0.name == "model.stl" }) {
                out.append(StudioItem(id: "jarvis-\(s.id)", kind: .scan, name: s.name ?? s.id, detail: "on Jarvis",
                                      printSource: "scan:\(s.id)", glbPath: "/api/headset/print/scan/\(s.id)/glb",
                                      sizeMM: s.sizeMM))
            }
        }
        scans = out
    }

    func searchLibrary() async {
        let q = query.trimmingCharacters(in: .whitespaces)
        let path = q.isEmpty ? "/api/headset/models?limit=60"
            : "/api/headset/models?limit=60&q=\(q.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? q)"
        do {
            let list = try await API.get(path, as: RemoteModels.self)
            library = list.models.filter { $0.viewable != false }.map { m in
                let design = !m.id.hasPrefix("lib-")
                let bits = [design ? "Jarvis design" : m.folder, m.type?.uppercased(), m.mb.map { String(format: "%.1f MB", $0) }]
                return StudioItem(id: m.id, kind: design ? .design : .library, name: m.name ?? m.file ?? m.id,
                                  detail: bits.compactMap { $0 }.joined(separator: " · "),
                                  printSource: design ? "design:\(m.id)" : m.id,
                                  glbPath: "/api/headset/models/\(m.id)/glb", sizeMM: m.size_mm)
            }
            libraryNote = library.isEmpty ? (q.isEmpty ? "Nothing viewed yet. Search the library." : "Nothing matches \u{201C}\(q)\u{201D}.") : ""
        } catch {
            libraryNote = "The library didn't load: \(error.localizedDescription)"
        }
    }

    // MARK: Viewer

    func open(_ item: StudioItem) async {
        selected = item
        node = nil
        viewerStatus = "Loading \(item.name)…"
        do {
            let loaded: SCNNode
            if let url = item.localUSDZ {
                loaded = try await Task.detached { try SCNScene(url: url).rootNode.flattenedClone() }.value
            } else if let path = item.glbPath {
                let data = try await API.data(path)
                loaded = try GLB.node(from: data)
            } else {
                throw GLB.Failure.missing("file")
            }
            guard selected?.id == item.id else { return }
            node = loaded
            viewerStatus = ""
        } catch {
            guard selected?.id == item.id else { return }
            viewerStatus = "Couldn't open \(item.name): \(error.localizedDescription)"
        }
    }

    // MARK: Printing

    func refreshFarm() async {
        if let fleet = try? await API.get("/api/printers", as: Fleet.self) {
            printers = fleet.printers
            materials = fleet.materials ?? materials
        }
        if let q = try? await API.get("/api/printers/queue", as: Queue.self) { jobs = q.jobs }
    }

    func queue(_ item: StudioItem, material: String?, quality: String, copies: Int, printer: String?) async {
        var source = item.printSource
        if source == nil, let id = item.localScanID, let scan = ScanStore.shared.scans.first(where: { $0.id == id }) {
            flash = "Sending \(item.name) to Jarvis first…"
            await ScanStore.shared.upload(scan)
            source = ScanStore.shared.scans.first(where: { $0.id == id })?.uploaded.map { "scan:\($0)" }
        }
        guard let source else {
            flash = ScanStore.shared.lastError ?? "\(item.name) isn't on Jarvis yet."
            return
        }
        var body: [String: Any] = ["source": source, "quality": quality, "copies": copies]
        if let material { body["material"] = material }
        if let printer { body["printer"] = printer }
        do {
            try await API.post("/api/headset/print", body)
            flash = "\(item.name) is in the queue."
            await loadScans()
        } catch {
            flash = "Couldn't queue it: \(error.localizedDescription)"
        }
        await refreshFarm()
    }

    func drop(_ job: PrintJob) async {
        do {
            try await API.delete("/api/printers/queue/\(job.id)")
            flash = "Dropped \(job.name)."
        } catch {
            flash = error.localizedDescription
        }
        await refreshFarm()
    }

    func act(_ p: Printer, _ action: String) async {
        let path = "/api/printers/\(p.name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? p.name)/action"
        do {
            try await API.post(path, ["action": action])
            flash = "\(p.name): \(action) sent"
        } catch {
            flash = error.localizedDescription
        }
        await refreshFarm()
    }

    private struct RemoteScans: Decodable {
        let scans: [Scan]
        struct Scan: Decodable {
            let id: String
            let name: String?
            let sizeMM: [Double]?
            let files: [File]
        }
        struct File: Decodable { let name: String }
    }
    private struct RemoteModels: Decodable {
        let models: [Model]
        struct Model: Decodable {
            let id: String
            let name: String?
            let file: String?
            let folder: String?
            let type: String?
            let mb: Double?
            let viewable: Bool?
            let size_mm: [Double]?
        }
    }
    private struct Queue: Decodable { let jobs: [PrintJob] }
}

struct StudioView: View {
    @StateObject private var studio = StudioModel()
    @State private var printing: StudioItem?
    @State private var confirmCancel: Printer?

    var body: some View {
        NavigationStack {
            GeometryReader { geo in
                let wide = geo.size.width > geo.size.height
                Group {
                    if wide {
                        HStack(spacing: 12) {
                            ModelShelf(studio: studio).frame(width: 300)
                            viewer
                            PrinterWall(studio: studio, confirmCancel: $confirmCancel).frame(width: 340)
                        }
                    } else {
                        VStack(spacing: 12) {
                            HStack(spacing: 12) {
                                ModelShelf(studio: studio).frame(width: 300)
                                viewer
                            }
                            PrinterWall(studio: studio, confirmCancel: $confirmCancel).frame(height: geo.size.height * 0.42)
                        }
                    }
                }
                .padding(12)
            }
            .navigationTitle("Studio")
            .navigationBarTitleDisplayMode(.inline)
            .overlay(alignment: .bottom) {
                if let flash = studio.flash {
                    Text(flash)
                        .padding(.horizontal, 14).padding(.vertical, 8)
                        .background(.thinMaterial, in: Capsule())
                        .padding(.bottom, 16)
                        .task {
                            try? await Task.sleep(for: .seconds(4))
                            studio.flash = nil
                        }
                }
            }
            .sheet(item: $printing) { item in PrintSheet(item: item, studio: studio) }
            .confirmationDialog("Cancel the print on \(confirmCancel?.name ?? "")?",
                                isPresented: Binding(get: { confirmCancel != nil }, set: { if !$0 { confirmCancel = nil } }),
                                titleVisibility: .visible) {
                Button("Cancel print", role: .destructive) {
                    if let p = confirmCancel { Task { await studio.act(p, "cancel") } }
                }
                Button("Keep printing", role: .cancel) {}
            }
            .task {
                await studio.loadScans()
                await studio.searchLibrary()
                #if DEBUG
                // Simulator testing: SIMCTL_CHILD_JARVIS_STUDIO_PICK=<words> opens the first match.
                if let pick = ProcessInfo.processInfo.environment["JARVIS_STUDIO_PICK"]?.lowercased(),
                   await { if !studio.scans.contains(where: { $0.name.lowercased().contains(pick) }) {
                       studio.query = pick; await studio.searchLibrary() }; return true }(),
                   let item = (studio.scans + studio.library).first(where: { $0.name.lowercased().contains(pick) }) {
                    studio.shelf = item.kind == .scan ? .scans : .library
                    await studio.open(item)
                }
                #endif
            }
            .task {
                while !Task.isCancelled {
                    await studio.refreshFarm()
                    try? await Task.sleep(for: .seconds(15))
                }
            }
        }
    }

    private var viewer: some View {
        ZStack {
            ModelViewer(node: studio.node)
            if !studio.viewerStatus.isEmpty {
                Text(studio.viewerStatus).foregroundStyle(.secondary).padding()
                    .background(.black.opacity(0.4), in: RoundedRectangle(cornerRadius: 8))
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 14))
        .overlay(alignment: .bottom) {
            if let item = studio.selected {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.name).font(.headline)
                        if let node = studio.node {
                            let s = node.sizeMM
                            Text(String(format: "%.1f × %.1f × %.1f mm", s.x, s.y, s.z)).font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    }
                    Spacer()
                    Button { printing = item } label: { Label("Print", systemImage: "printer.fill") }
                        .buttonStyle(.borderedProminent)
                        .disabled(item.printSource == nil && item.localScanID == nil)
                }
                .padding(12)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                .padding(10)
            }
        }
        .overlay(alignment: .topLeading) {
            Text("250 mm bed · 25 mm grid").font(.caption2).foregroundStyle(.secondary).padding(10)
        }
    }
}

private struct ModelShelf: View {
    @ObservedObject var studio: StudioModel

    var body: some View {
        VStack(spacing: 8) {
            Picker("Shelf", selection: $studio.shelf) {
                ForEach(StudioModel.Shelf.allCases, id: \.self) { Text($0.rawValue) }
            }
            .pickerStyle(.segmented)
            if studio.shelf == .library {
                TextField("Search the library", text: $studio.query)
                    .textFieldStyle(.roundedBorder)
                    .submitLabel(.search)
                    .onSubmit { Task { await studio.searchLibrary() } }
                if !studio.libraryNote.isEmpty {
                    Text(studio.libraryNote).font(.caption).foregroundStyle(.secondary)
                }
            } else if studio.scans.isEmpty {
                Text("No object scans yet. Use Scan › Object on the iPad or the phone.").font(.caption).foregroundStyle(.secondary)
            }
            List(studio.items, selection: Binding(get: { studio.selected?.id },
                                                  set: { id in if let item = studio.items.first(where: { $0.id == id }) { Task { await studio.open(item) } } })) { item in
                VStack(alignment: .leading, spacing: 2) {
                    HStack {
                        Image(systemName: item.kind == .scan ? "cube" : item.kind == .design ? "wand.and.stars" : "shippingbox")
                            .foregroundStyle(.secondary)
                        Text(item.name).lineLimit(1)
                    }
                    Text(item.detail).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                }
                .tag(item.id)
            }
            .listStyle(.plain)
            .refreshable {
                if studio.shelf == .scans { await studio.loadScans() } else { await studio.searchLibrary() }
            }
        }
        .padding(10)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 14))
    }
}

private struct PrinterWall: View {
    @ObservedObject var studio: StudioModel
    @Binding var confirmCancel: Printer?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                Text("PRINTERS").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 300), spacing: 10)], spacing: 10) {
                    ForEach(studio.printers) { p in
                        PrinterCard(printer: p) { action in
                            if action == "cancel" { confirmCancel = p } else { Task { await studio.act(p, action) } }
                        }
                    }
                }
                Text("QUEUE").font(.caption.weight(.semibold)).foregroundStyle(.secondary).padding(.top, 6)
                if studio.jobs.isEmpty { Text("Nothing waiting.").font(.caption).foregroundStyle(.secondary) }
                ForEach(studio.jobs) { job in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(job.name).font(.subheadline).lineLimit(1)
                            Text([job.status, job.printer, job.material?.uppercased(), job.quality,
                                  (job.copies ?? 1) > 1 ? "×\(job.copies!)" : nil, job.step,
                                  job.est_min.map { "\($0) min" }].compactMap { $0 }.joined(separator: " · "))
                                .font(.caption2).foregroundStyle(job.error == nil ? Color.secondary : Color.red)
                        }
                        Spacer()
                        if job.status == "queued" {
                            Button(role: .destructive) { Task { await studio.drop(job) } } label: { Image(systemName: "xmark.circle") }
                                .buttonStyle(.borderless)
                        }
                    }
                    .padding(8)
                    .background(.background.opacity(0.4), in: RoundedRectangle(cornerRadius: 8))
                }
            }
            .padding(10)
        }
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 14))
    }
}

/// One printer with its camera refreshing every few seconds while the card is on screen.
private struct PrinterCard: View {
    let printer: Printer
    let act: (String) -> Void
    @State private var frame: UIImage?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if printer.camera == true {
                ZStack {
                    Color.black
                    if let frame { Image(uiImage: frame).resizable().scaledToFit() } else { ProgressView() }
                }
                .aspectRatio(16 / 9, contentMode: .fit)
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .task(id: printer.name) {
                    let path = "/api/printers/\(printer.name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? printer.name)/snapshot"
                    while !Task.isCancelled {
                        if let data = try? await API.data(path), let image = UIImage(data: data) { frame = image }
                        try? await Task.sleep(for: .seconds(printer.state == "printing" ? 3 : 15))
                    }
                }
            }
            PrinterRow(printer: printer, act: act)
        }
        .padding(8)
        .background(.background.opacity(0.4), in: RoundedRectangle(cornerRadius: 10))
    }
}

private struct PrintSheet: View {
    let item: StudioItem
    @ObservedObject var studio: StudioModel
    @Environment(\.dismiss) private var dismiss
    @State private var material = ""
    @State private var quality = "standard"
    @State private var copies = 1
    @State private var printer = ""
    @State private var sending = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LabeledContent("Model", value: item.name)
                    if let node = studio.node, studio.selected?.id == item.id {
                        let s = node.sizeMM
                        LabeledContent("Size", value: String(format: "%.1f × %.1f × %.1f mm", s.x, s.y, s.z))
                    }
                }
                Section {
                    Picker("Filament", selection: $material) {
                        Text("Whatever's loaded").tag("")
                        ForEach(studio.materials, id: \.self) { Text($0.replacingOccurrences(of: "_", with: " ").uppercased()).tag($0) }
                    }
                    Picker("Quality", selection: $quality) {
                        Text("Draft").tag("draft"); Text("Standard").tag("standard"); Text("Fine").tag("fine")
                    }
                    .pickerStyle(.segmented)
                    Stepper("Copies: \(copies)", value: $copies, in: 1...20)
                    Picker("Printer", selection: $printer) {
                        Text("First free one").tag("")
                        ForEach(studio.printers) { Text($0.name).tag($0.name) }
                    }
                } footer: {
                    Text("It goes into the print queue; the farm slices it and starts it when a printer with a clear bed is free.")
                }
            }
            .navigationTitle("Print")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Queue \(item.name)") {
                        sending = true
                        Task {
                            await studio.queue(item, material: material.isEmpty ? nil : material, quality: quality,
                                               copies: copies, printer: printer.isEmpty ? nil : printer)
                            dismiss()
                        }
                    }
                    .disabled(sending)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
