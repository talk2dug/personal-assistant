import ARKit
import RealityKit
import SwiftUI

/// The Area scan: ARKit's LiDAR mesh of a yard, driveway or trail, north-aligned (gravityAndHeading)
/// so the rover map's x is east and y is north. Walk it slowly with the phone at waist height,
/// pointed a little down; LiDAR reaches about 5 m.
@MainActor
final class AreaScanner: NSObject, ObservableObject, ARSessionDelegate {
    enum Stage: Equatable { case scanning, processing(String), done(ScanRecord), failed(String) }

    @Published var stage: Stage = .scanning
    @Published var triangles = 0
    @Published var tracking = "Starting…"
    @Published var elapsed = 0

    let arView = ARView(frame: .zero, cameraMode: .ar, automaticallyConfigureSession: false)
    private let location = ScanLocation()
    private var timer: Timer?
    private let kind: ScanRecord.Kind

    static var isSupported: Bool { ARWorldTrackingConfiguration.supportsSceneReconstruction(.mesh) }

    init(kind: ScanRecord.Kind = .area) {
        self.kind = kind
        super.init()
    }

    func start() {
        let config = ARWorldTrackingConfiguration()
        config.sceneReconstruction = .mesh
        config.worldAlignment = .gravityAndHeading
        config.planeDetection = [.horizontal]
        arView.session.delegate = self
        arView.debugOptions = [.showSceneUnderstanding]
        arView.environment.sceneUnderstanding.options = []
        arView.renderOptions = [.disableMotionBlur, .disableDepthOfField]
        arView.session.run(config, options: [.resetTracking, .removeExistingAnchors])
        location.start()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.tick() }
        }
    }

    func cancel() {
        timer?.invalidate()
        arView.session.pause()
        location.stop()
    }

    private func tick() {
        elapsed += 1
        let anchors = arView.session.currentFrame?.anchors.compactMap { $0 as? ARMeshAnchor } ?? []
        triangles = anchors.reduce(0) { $0 + $1.geometry.faces.count }
    }

    nonisolated func session(_ session: ARSession, cameraDidChangeTrackingState camera: ARCamera) {
        let text: String
        switch camera.trackingState {
        case .normal: text = ""
        case .notAvailable: text = "Tracking unavailable"
        case .limited(.excessiveMotion): text = "Slow down"
        case .limited(.insufficientFeatures): text = "Not enough detail here — point at textured ground"
        case .limited(.initializing), .limited(.relocalizing): text = "Hold still a moment…"
        case .limited: text = "Tracking limited"
        }
        Task { @MainActor in self.tracking = text }
    }

    func finish(name: String) {
        timer?.invalidate()
        let anchors = arView.session.currentFrame?.anchors.compactMap { $0 as? ARMeshAnchor } ?? []
        arView.session.pause()
        location.stop()
        guard !anchors.isEmpty else {
            stage = .failed("No mesh was captured. Move slowly and keep the ground in view.")
            return
        }
        stage = .processing("Building the mesh…")
        let mesh = MeshData(anchors: anchors)
        let kind = self.kind
        var record = ScanRecord(id: "", kind: kind, name: name, created: Date(), files: [], summary: "")
        location.apply(to: &record)
        record.northAligned = true
        record.mapYHeadingDeg = 0
        Task.detached(priority: .userInitiated) {
            do {
                let result = try Self.process(mesh: mesh, record: record) { text in
                    Task { @MainActor in self.stage = .processing(text) }
                }
                await MainActor.run {
                    ScanStore.shared.save(result)
                    self.stage = .done(result)
                }
            } catch {
                await MainActor.run { self.stage = .failed("Couldn't save the scan: \(error.localizedDescription)") }
            }
        }
    }

    nonisolated private static func process(mesh: MeshData, record: ScanRecord,
                                            progress: (String) -> Void) throws -> ScanRecord {
        var record = record
        let (id, folder) = ScanStore.newScan(kind: record.kind)
        record.id = id
        progress("Writing the mesh…")
        try mesh.writePLY(to: folder.appending(path: "mesh.ply"))
        try mesh.writeUSDZ(to: folder.appending(path: "model.usdz"))
        progress("Drawing the rover map…")
        guard let b = mesh.bounds else { throw CocoaError(.fileWriteUnknown) }
        // map y = -z, so the z range flips.
        var grid = OccupancyGrid(minX: b.min.x, minY: -b.max.z, maxX: b.max.x, maxY: -b.min.z)
        grid.addMesh(mesh)
        try grid.write(to: folder)
        record.grid = grid.info
        record.triangles = mesh.triangleCount
        record.files = ["mesh.ply", "model.usdz", "map.png", "map.yaml"]
        let size = b.max - b.min
        record.summary = String(format: "%.0f × %.0f m, %.0f m² mapped, %@ triangles",
                                size.x, size.z, grid.mappedArea,
                                mesh.triangleCount.formatted(.number.notation(.compactName)))
        return record
    }
}

struct AreaScanView: View {
    @StateObject private var scanner: AreaScanner
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var naming = false

    init(kind: ScanRecord.Kind = .area) { _scanner = StateObject(wrappedValue: AreaScanner(kind: kind)) }

    var body: some View {
        ZStack {
            ARViewContainer(view: scanner.arView).ignoresSafeArea()
            VStack {
                HStack {
                    Button("Cancel") { scanner.cancel(); dismiss() }
                        .buttonStyle(.bordered)
                    Spacer()
                    Text(String(format: "%d:%02d", scanner.elapsed / 60, scanner.elapsed % 60)).monospacedDigit()
                        .padding(.horizontal, 10).padding(.vertical, 6)
                        .background(.thinMaterial, in: Capsule())
                }
                .padding()
                if !scanner.tracking.isEmpty {
                    Text(scanner.tracking)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .background(.orange.opacity(0.85), in: Capsule())
                }
                Spacer()
                bottom
            }
        }
        .onAppear { scanner.start() }
        .onDisappear { if case .scanning = scanner.stage { scanner.cancel() } }
        .alert("Name this scan", isPresented: $naming) {
            TextField("Back yard, driveway…", text: $name)
            Button("Save") { scanner.finish(name: name.isEmpty ? "Outdoor area" : name) }
            Button("Keep scanning", role: .cancel) {}
        }
    }

    @ViewBuilder private var bottom: some View {
        VStack(spacing: 12) {
            switch scanner.stage {
            case .scanning:
                Text("\(scanner.triangles.formatted()) triangles")
                    .font(.headline)
                Text("Walk slowly with the phone pointed at the ground ahead. Cover the edges and anything a rover could hit.")
                    .font(.footnote).multilineTextAlignment(.center).foregroundStyle(.secondary)
                Button { naming = true } label: { Label("Finish", systemImage: "checkmark").frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                    .disabled(scanner.triangles == 0)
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

struct ARViewContainer: UIViewRepresentable {
    let view: ARView
    func makeUIView(context: Context) -> ARView { view }
    func updateUIView(_ uiView: ARView, context: Context) {}
}
