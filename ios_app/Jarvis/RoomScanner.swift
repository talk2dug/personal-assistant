import ARKit
import RoomPlan
import SwiftUI

/// The Room scan: Apple's RoomPlan for clean walls, doors and furniture, plus whatever LiDAR mesh
/// ARKit built underneath it, so clutter RoomPlan ignores (shoes, cables, a bin) still lands on the
/// rover map. Output: model.usdz (the floor plan in 3D), room.json (RoomPlan's CapturedRoom),
/// mesh.ply when there is one, and map.png + map.yaml.
@MainActor
final class RoomScanner: NSObject, ObservableObject, RoomCaptureViewDelegate {
    enum Stage: Equatable { case scanning, reviewing, processing(String), done(ScanRecord), failed(String) }

    @Published var stage: Stage = .scanning

    let captureView = RoomCaptureView(frame: .zero)
    private let location = ScanLocation()
    private var meshAnchors: [ARMeshAnchor] = []
    private var finalRoom: CapturedRoom?
    private var heading: Double?

    static var isSupported: Bool { RoomCaptureSession.isSupported }

    override init() {
        super.init()
        captureView.delegate = self
    }

    // RoomCaptureViewDelegate requires NSCoding; the scanner is never archived.
    nonisolated required init?(coder: NSCoder) { nil }
    nonisolated func encode(with coder: NSCoder) {}

    func start() {
        location.start()
        captureView.captureSession.run(configuration: RoomCaptureSession.Configuration())
    }

    /// Stop capturing; RoomPlan then shows its processed model and calls didPresent.
    func stop() {
        heading = location.heading
        meshAnchors = captureView.captureSession.arSession.currentFrame?.anchors.compactMap { $0 as? ARMeshAnchor } ?? []
        captureView.captureSession.stop()
        stage = .reviewing
    }

    func cancel() {
        captureView.captureSession.stop()
        location.stop()
    }

    nonisolated func captureView(shouldPresent roomDataForProcessing: CapturedRoomData, error: Error?) -> Bool { true }

    nonisolated func captureView(didPresent processedResult: CapturedRoom, error: Error?) {
        Task { @MainActor in
            if let error {
                self.stage = .failed("RoomPlan couldn't finish the room: \(error.localizedDescription)")
            } else {
                self.finalRoom = processedResult
            }
        }
    }

    var ready: Bool { finalRoom != nil }

    func save(name: String) {
        guard let room = finalRoom else { return }
        location.stop()
        stage = .processing("Saving the floor plan…")
        var record = ScanRecord(id: "", kind: .room, name: name, created: Date(), files: [], summary: "")
        location.apply(to: &record)
        record.mapYHeadingDeg = heading
        let mesh = MeshData(anchors: meshAnchors)
        let (id, folder) = ScanStore.newScan(kind: .room)
        record.id = id
        do {
            // RoomPlan's own export must run here; the map and mesh go to the background.
            try room.export(to: folder.appending(path: "model.usdz"), exportOptions: .parametric)
            let encoder = JSONEncoder()
            try encoder.encode(room).write(to: folder.appending(path: "room.json"))
        } catch {
            stage = .failed("Couldn't export the room: \(error.localizedDescription)")
            return
        }
        let plan = RoomPlanShapes(room)
        Task.detached(priority: .userInitiated) {
            do {
                let result = try Self.process(plan: plan, mesh: mesh, record: record, folder: folder)
                await MainActor.run {
                    ScanStore.shared.save(result)
                    self.stage = .done(result)
                }
            } catch {
                await MainActor.run { self.stage = .failed("Couldn't save the scan: \(error.localizedDescription)") }
            }
        }
    }

    nonisolated private static func process(plan: RoomPlanShapes, mesh: MeshData, record: ScanRecord,
                                            folder: URL) throws -> ScanRecord {
        var record = record
        var files = ["model.usdz", "room.json"]
        var pts = plan.allPoints
        if !mesh.isEmpty {
            try mesh.writePLY(to: folder.appending(path: "mesh.ply"))
            files.append("mesh.ply")
            pts += mesh.vertices.map(OccupancyGrid.mapPoint)
        }
        guard let first = pts.first else { throw CocoaError(.fileWriteUnknown) }
        var lo = first, hi = first
        for p in pts { lo = simd_min(lo, p); hi = simd_max(hi, p) }
        var grid = OccupancyGrid(minX: lo.x, minY: lo.y, maxX: hi.x, maxY: hi.y)
        // Order matters: floor, then the mesh's clutter, then furniture and walls, then doorways cut back open.
        for floor in plan.floors { grid.fill(polygon: floor, with: .free) }
        if !mesh.isEmpty { grid.addMesh(mesh) }
        for box in plan.objects { grid.fill(polygon: box, with: .occupied) }
        for wall in plan.walls { grid.line(from: wall.0, to: wall.1, thickness: 0.12, with: .occupied) }
        for door in plan.doorways { grid.line(from: door.0, to: door.1, thickness: 0.3, with: .free) }
        try grid.write(to: folder)
        files += ["map.png", "map.yaml"]
        record.files = files
        record.grid = grid.info
        record.triangles = mesh.isEmpty ? nil : mesh.triangleCount
        record.summary = String(format: "%.1f × %.1f m, %d walls, %d doors, %d objects",
                                hi.x - lo.x, hi.y - lo.y, plan.walls.count, plan.doorways.count, plan.objects.count)
        return record
    }
}

/// RoomPlan's surfaces flattened to the map frame (x, -z), so the map can be drawn off the main actor.
struct RoomPlanShapes: Sendable {
    var floors: [[SIMD2<Float>]] = []
    var walls: [(SIMD2<Float>, SIMD2<Float>)] = []
    var doorways: [(SIMD2<Float>, SIMD2<Float>)] = []
    var objects: [[SIMD2<Float>]] = []

    var allPoints: [SIMD2<Float>] { floors.flatMap { $0 } + walls.flatMap { [$0.0, $0.1] } + objects.flatMap { $0 } }

    init(_ room: CapturedRoom) {
        func world(_ t: simd_float4x4, _ p: SIMD3<Float>) -> SIMD2<Float> {
            OccupancyGrid.mapPoint(SIMD3((t * SIMD4(p, 1)).x, (t * SIMD4(p, 1)).y, (t * SIMD4(p, 1)).z))
        }
        /// The bottom edge of a vertical surface (a wall, door or opening): local x spans its width.
        func baseline(_ s: CapturedRoom.Surface) -> (SIMD2<Float>, SIMD2<Float>) {
            let w = s.dimensions.x / 2, h = s.dimensions.y / 2
            return (world(s.transform, SIMD3(-w, -h, 0)), world(s.transform, SIMD3(w, -h, 0)))
        }
        for f in room.floors {
            if f.polygonCorners.count >= 3 {
                floors.append(f.polygonCorners.map { world(f.transform, $0) })
            } else {
                let w = f.dimensions.x / 2, h = f.dimensions.y / 2
                floors.append([SIMD3(-w, -h, 0), SIMD3(w, -h, 0), SIMD3(w, h, 0), SIMD3(-w, h, 0)].map { world(f.transform, $0) })
            }
        }
        walls = room.walls.map(baseline)
        doorways = room.doors.filter {
            if case .door(let isOpen) = $0.category { return isOpen }
            return true
        }.map(baseline) + room.openings.map(baseline)
        objects = room.objects.map { o in
            let w = o.dimensions.x / 2, d = o.dimensions.z / 2
            return [SIMD3(-w, 0, -d), SIMD3(w, 0, -d), SIMD3(w, 0, d), SIMD3(-w, 0, d)].map { world(o.transform, $0) }
        }
    }
}

struct RoomScanView: View {
    @StateObject private var scanner = RoomScanner()
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var naming = false

    var body: some View {
        ZStack {
            RoomCaptureContainer(view: scanner.captureView).ignoresSafeArea()
            VStack {
                HStack {
                    Button("Cancel") { scanner.cancel(); dismiss() }.buttonStyle(.bordered)
                    Spacer()
                }
                .padding()
                Spacer()
                bottom
            }
        }
        .onAppear { scanner.start() }
        .alert("Name this room", isPresented: $naming) {
            TextField("Garage, living room…", text: $name)
            Button("Save") { scanner.save(name: name.isEmpty ? "Room" : name) }
            Button("Cancel", role: .cancel) {}
        }
    }

    @ViewBuilder private var bottom: some View {
        VStack(spacing: 12) {
            switch scanner.stage {
            case .scanning:
                Text("Walk the room slowly, pointing at each wall, the floor's edges, doors and furniture.")
                    .font(.footnote).multilineTextAlignment(.center).foregroundStyle(.secondary)
                Button { scanner.stop() } label: { Label("Done scanning", systemImage: "checkmark").frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent).controlSize(.large)
            case .reviewing:
                if scanner.ready {
                    Button { naming = true } label: { Label("Save room", systemImage: "square.and.arrow.down").frame(maxWidth: .infinity) }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                } else {
                    ProgressView("Finishing the floor plan…")
                }
            case .processing(let text):
                ProgressView(text)
            case .done(let record):
                Label("Saved: \(record.summary)", systemImage: "checkmark.circle.fill")
                Button("Done") { dismiss() }.buttonStyle(.borderedProminent)
            case .failed(let message):
                Text(message).foregroundStyle(.orange)
                Button("Close") { dismiss() }.buttonStyle(.bordered)
            }
        }
        .padding()
        .frame(maxWidth: .infinity)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 20))
        .padding()
    }
}

struct RoomCaptureContainer: UIViewRepresentable {
    let view: RoomCaptureView
    func makeUIView(context: Context) -> RoomCaptureView { view }
    func updateUIView(_ uiView: RoomCaptureView, context: Context) {}
}
