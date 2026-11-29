import QuickLook
import SwiftUI

/// The Scan tab: LiDAR scans of a room, an outdoor area or an object. Rooms and areas become
/// rover maps; objects become STLs for the printers. Each scan is kept on the phone and sent to
/// Jarvis (routes/scans.py) as soon as it's saved.
struct ScanView: View {
    @ObservedObject private var store = ScanStore.shared
    @State private var capturing: ScanRecord.Kind?

    var body: some View {
        NavigationStack {
            List {
                Section {
                    ForEach(ScanRecord.Kind.allCases, id: \.self) { kind in
                        Button { capturing = kind } label: {
                            HStack(spacing: 14) {
                                Image(systemName: kind.symbol).font(.title2).frame(width: 36)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Scan \(kind.title.lowercased())").font(.headline)
                                    Text(blurb(kind)).font(.footnote).foregroundStyle(.secondary)
                                }
                            }
                            .padding(.vertical, 4)
                        }
                        .disabled(!supported(kind))
                    }
                } footer: {
                    if !ScanRecord.Kind.allCases.allSatisfy(supported) {
                        Text("Some scans need the LiDAR sensor (iPhone Pro).")
                    }
                }
                if let error = store.lastError {
                    Text(error).foregroundStyle(.orange)
                }
                Section("Scans") {
                    if store.scans.isEmpty {
                        Text("Nothing scanned yet.").foregroundStyle(.secondary)
                    }
                    ForEach(store.scans) { scan in
                        NavigationLink(value: scan) { ScanRow(scan: scan) }
                    }
                    .onDelete { offsets in offsets.map { store.scans[$0] }.forEach(store.delete) }
                }
            }
            .navigationTitle("Scan")
            .navigationDestination(for: ScanRecord.self) { ScanDetailView(id: $0.id) }
            .fullScreenCover(item: $capturing, onDismiss: uploadPending) { kind in
                switch kind {
                case .room: RoomScanView()
                case .area: AreaScanView()
                case .object: ObjectScanView()
                }
            }
            .task { uploadPending() }
        }
    }

    private func supported(_ kind: ScanRecord.Kind) -> Bool {
        switch kind {
        case .room: return RoomScanner.isSupported
        case .area: return AreaScanner.isSupported
        case .object: return ObjectScanner.isSupported
        }
    }

    private func blurb(_ kind: ScanRecord.Kind) -> String {
        switch kind {
        case .room: return "Floor plan and furniture, turned into a map for the rovers."
        case .area: return "A yard, driveway or trail as a 3D mesh and a north-up rover map."
        case .object: return "A 3D model at real size, saved as an STL for printing."
        }
    }

    /// Anything not yet on Jarvis goes up now (a scan saved while away from the tailnet waits here).
    private func uploadPending() {
        for scan in store.scans where scan.uploaded == nil {
            Task { await store.upload(scan) }
        }
    }
}

extension ScanRecord.Kind: Identifiable { var id: String { rawValue } }

struct ScanRow: View {
    @ObservedObject private var store = ScanStore.shared
    let scan: ScanRecord

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: scan.kind.symbol).frame(width: 28)
            VStack(alignment: .leading, spacing: 2) {
                Text(scan.name).font(.body.weight(.semibold))
                Text(scan.summary).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                Text(scan.created.formatted(date: .abbreviated, time: .shortened)).font(.caption2).foregroundStyle(.secondary)
            }
            Spacer()
            if let progress = store.uploading[scan.id] {
                ProgressView(value: progress).frame(width: 40)
            } else if scan.uploaded != nil {
                Image(systemName: "checkmark.icloud").foregroundStyle(.green)
            } else {
                Image(systemName: "icloud.slash").foregroundStyle(.secondary)
            }
        }
    }
}

struct ScanDetailView: View {
    @ObservedObject private var store = ScanStore.shared
    let id: String
    @State private var preview: URL?
    @State private var renaming = false
    @State private var newName = ""
    @Environment(\.dismiss) private var dismiss

    private var scan: ScanRecord? { store.scans.first { $0.id == id } }

    var body: some View {
        if let scan {
            List {
                Section {
                    if scan.files.contains("model.usdz") {
                        Button { preview = store.file("model.usdz", of: scan) } label: {
                            Label("View in 3D", systemImage: "view.3d")
                        }
                    }
                    Text(scan.summary).font(.subheadline)
                    if let size = scan.sizeMM, size.count == 3 {
                        LabeledContent("Print size", value: String(format: "%.1f × %.1f × %.1f mm", size[0], size[1], size[2]))
                    }
                    if let lat = scan.latitude, let lon = scan.longitude {
                        LabeledContent("Where", value: String(format: "%.5f, %.5f (±%.0f m)", lat, lon, scan.accuracyM ?? 0))
                    }
                }
                if scan.files.contains("map.png") {
                    Section {
                        if let image = UIImage(contentsOfFile: store.file("map.png", of: scan).path) {
                            Image(uiImage: image)
                                .interpolation(.none)
                                .resizable()
                                .scaledToFit()
                                .frame(maxHeight: 360)
                                .frame(maxWidth: .infinity)
                        }
                        if let grid = scan.grid {
                            Text(mapCaption(scan, grid)).font(.caption).foregroundStyle(.secondary)
                        }
                    } header: {
                        Text("Rover map")
                    }
                }
                Section("Files") {
                    ForEach(scan.files, id: \.self) { name in
                        ShareLink(item: store.file(name, of: scan)) {
                            HStack {
                                Text(name)
                                Spacer()
                                Text(size(of: store.file(name, of: scan))).foregroundStyle(.secondary)
                                Image(systemName: "square.and.arrow.up")
                            }
                        }
                    }
                }
                Section {
                    if let progress = store.uploading[scan.id] {
                        ProgressView("Sending to Jarvis…", value: progress)
                    } else if let remote = scan.uploaded {
                        LabeledContent("On Jarvis", value: remote).font(.caption)
                    } else {
                        Button("Send to Jarvis") { Task { await store.upload(scan) } }
                    }
                    Button("Delete scan", role: .destructive) {
                        store.delete(scan)
                        dismiss()
                    }
                }
            }
            .navigationTitle(scan.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                Button("Rename") { newName = scan.name; renaming = true }
            }
            .alert("Rename", isPresented: $renaming) {
                TextField("Name", text: $newName)
                Button("Save") { if !newName.isEmpty { store.rename(scan, to: newName) } }
                Button("Cancel", role: .cancel) {}
            }
            .quickLookPreview($preview)
        } else {
            Text("This scan was deleted.").foregroundStyle(.secondary)
        }
    }

    private func mapCaption(_ scan: ScanRecord, _ grid: ScanRecord.GridInfo) -> String {
        let up = scan.northAligned ? "North is up." :
            (scan.mapYHeadingDeg.map { String(format: "Up is %.0f° (the way you faced at the start).", $0) } ?? "Up is the way you faced at the start.")
        return String(format: "%d × %d cells at %.0f cm. White is clear, black is blocked, grey wasn't seen. %@ Obstacles are %.0f–%.0f cm above the ground.",
                      grid.width, grid.height, grid.resolution * 100, up, grid.stepHeight * 100, grid.clearance * 100)
    }

    private func size(of url: URL) -> String {
        let bytes = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        return ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
    }
}
