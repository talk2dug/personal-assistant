import RealityKit
import SwiftUI

/// The Object scan: Apple's Object Capture (guided photos with LiDAR depth), rebuilt into a model
/// on the phone, then written as model.usdz plus model.stl in millimetres, Z up and resting on the
/// bed, ready for the slicer. Scale is real-world, so a part measured at 42 mm prints at 42 mm.
@MainActor
final class ObjectScanner: ObservableObject {
    enum Stage: Equatable {
        case starting, ready, detecting, capturing, passDone, finishing
        case reconstructing(Double), done(ScanRecord), failed(String)
    }

    @Published var stage: Stage = .starting
    @Published var session: ObjectCaptureSession?
    @Published var feedback = ""
    @Published var passes = 1

    private let work: URL
    private var images: URL { work.appending(path: "Images", directoryHint: .isDirectory) }
    private var checkpoint: URL { work.appending(path: "Checkpoint", directoryHint: .isDirectory) }
    private var watchers: [Task<Void, Never>] = []
    private var name = "Object"

    static var isSupported: Bool { ObjectCaptureSession.isSupported && PhotogrammetrySession.isSupported }

    init() {
        work = FileManager.default.temporaryDirectory.appending(path: "ObjectCapture-\(UUID().uuidString)", directoryHint: .isDirectory)
    }

    func start() {
        let fm = FileManager.default
        try? fm.createDirectory(at: images, withIntermediateDirectories: true)
        try? fm.createDirectory(at: checkpoint, withIntermediateDirectories: true)
        let s = ObjectCaptureSession()
        var config = ObjectCaptureSession.Configuration()
        config.checkpointDirectory = checkpoint
        s.start(imagesDirectory: images, configuration: config)
        session = s
        watchers = [
            Task { [weak self] in
                for await state in s.stateUpdates { self?.handle(state) }
            },
            Task { [weak self] in
                for await items in s.feedbackUpdates { self?.feedback = Self.describe(items) }
            },
            Task { [weak self] in
                for await done in s.userCompletedScanPassUpdates where done { self?.stage = .passDone }
            },
        ]
    }

    private func handle(_ state: ObjectCaptureSession.CaptureState) {
        switch state {
        case .ready: stage = .ready
        case .detecting: stage = .detecting
        case .capturing: if stage != .passDone { stage = .capturing }
        case .finishing: stage = .finishing
        case .completed: Task { await reconstruct() }
        case .failed(let error): stage = .failed("Capture failed: \(error.localizedDescription)")
        default: break
        }
    }

    private static func describe(_ items: Set<ObjectCaptureSession.Feedback>) -> String {
        if items.contains(.objectTooClose) { return "Too close — back up" }
        if items.contains(.objectTooFar) { return "Too far — move closer" }
        if items.contains(.movingTooFast) { return "Slow down" }
        if items.contains(.environmentTooDark) || items.contains(.environmentLowLight) { return "More light, please" }
        if items.contains(.outOfFieldOfView) { return "Keep the object in view" }
        return ""
    }

    // Buttons
    func detect() { _ = session?.startDetecting() }
    func capture() { session?.startCapturing() }
    func resetBox() { session?.resetDetection() }
    func anotherPass(flipped: Bool) {
        passes += 1
        if flipped { session?.beginNewScanPassAfterFlip() } else { session?.beginNewScanPass() }
        stage = .capturing
    }
    func finish(name: String) {
        self.name = name
        session?.finish()
    }
    func cancel() {
        session?.cancel()
        cleanUp()
    }
    var shots: Int { session?.numberOfShotsTaken ?? 0 }

    private func cleanUp() {
        watchers.forEach { $0.cancel() }
        session = nil
        try? FileManager.default.removeItem(at: work)
    }

    /// Photogrammetry on the phone: a few minutes, and the app has to stay open meanwhile.
    private func reconstruct() async {
        watchers.forEach { $0.cancel() }
        session = nil          // Apple's guidance: free the capture session's memory first
        stage = .reconstructing(0)
        let (id, folder) = ScanStore.newScan(kind: .object)
        let usdz = folder.appending(path: "model.usdz")
        do {
            var config = PhotogrammetrySession.Configuration()
            config.checkpointDirectory = checkpoint
            let photogrammetry = try PhotogrammetrySession(input: images, configuration: config)
            try photogrammetry.process(requests: [.modelFile(url: usdz)])
            outputs: for try await output in photogrammetry.outputs {
                switch output {
                case .requestProgress(_, let fraction): stage = .reconstructing(fraction)
                case .requestError(_, let error): throw error
                case .processingCancelled: throw CancellationError()
                case .processingComplete: break outputs
                default: break
                }
            }
            let name = self.name
            let shotCount = (try? FileManager.default.contentsOfDirectory(atPath: images.path).count) ?? 0
            let record = try await Task.detached(priority: .userInitiated) {
                let mesh = try MeshData(usdz: usdz)
                let size = try mesh.writeSTL(to: folder.appending(path: "model.stl"))
                var r = ScanRecord(id: id, kind: .object, name: name, created: Date(),
                                   files: ["model.usdz", "model.stl"], summary: "")
                r.sizeMM = [size.x, size.y, size.z]
                r.triangles = mesh.triangleCount
                r.summary = String(format: "%.0f × %.0f × %.0f mm, %@ triangles, %d photos", size.x, size.y, size.z,
                                   mesh.triangleCount.formatted(.number.notation(.compactName)), shotCount)
                return r
            }.value
            ScanStore.shared.save(record)
            stage = .done(record)
        } catch {
            try? FileManager.default.removeItem(at: folder)
            stage = .failed("Couldn't build the model: \(error.localizedDescription)")
        }
        try? FileManager.default.removeItem(at: work)
    }
}

struct ObjectScanView: View {
    @StateObject private var scanner = ObjectScanner()
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var naming = false

    var body: some View {
        ZStack {
            if let session = scanner.session {
                ObjectCaptureView(session: session).ignoresSafeArea()
            } else {
                Color.black.ignoresSafeArea()
            }
            VStack {
                HStack {
                    if !busy {
                        Button("Cancel") { scanner.cancel(); dismiss() }.buttonStyle(.bordered)
                    }
                    Spacer()
                    if scanner.stage == .capturing || scanner.stage == .passDone {
                        Text("Pass \(scanner.passes) · \(scanner.shots) photos")
                            .padding(.horizontal, 10).padding(.vertical, 6)
                            .background(.thinMaterial, in: Capsule())
                    }
                }
                .padding()
                if !scanner.feedback.isEmpty {
                    Text(scanner.feedback)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .background(.orange.opacity(0.85), in: Capsule())
                }
                Spacer()
                bottom
            }
        }
        .onAppear { scanner.start() }
        .alert("Name this object", isPresented: $naming) {
            TextField("Bracket, knob…", text: $name)
            Button("Build model") { scanner.finish(name: name.isEmpty ? "Object" : name) }
            Button("Cancel", role: .cancel) {}
        }
    }

    private var busy: Bool {
        switch scanner.stage {
        case .finishing, .reconstructing: return true
        default: return false
        }
    }

    @ViewBuilder private var bottom: some View {
        VStack(spacing: 12) {
            switch scanner.stage {
            case .starting:
                ProgressView("Starting the camera…")
            case .ready:
                Text("Put the object on a plain, non-shiny surface with room to walk all the way around it.")
                    .font(.footnote).multilineTextAlignment(.center).foregroundStyle(.secondary)
                Button { scanner.detect() } label: { Text("Find the object").frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent).controlSize(.large)
            case .detecting:
                Text("Fit the box around the object, then start.")
                    .font(.footnote).foregroundStyle(.secondary)
                HStack {
                    Button("Reset box") { scanner.resetBox() }.buttonStyle(.bordered)
                    Button { scanner.capture() } label: { Text("Start capture").frame(maxWidth: .infinity) }
                        .buttonStyle(.borderedProminent)
                }
                .controlSize(.large)
            case .capturing:
                Text("Circle the object slowly. The ring fills in as photos are taken.")
                    .font(.footnote).multilineTextAlignment(.center).foregroundStyle(.secondary)
            case .passDone:
                Text("Pass done. Another pass from higher or lower, or flip it to get the bottom.")
                    .font(.footnote).multilineTextAlignment(.center).foregroundStyle(.secondary)
                HStack {
                    Button("Another pass") { scanner.anotherPass(flipped: false) }
                    Button("Flip it") { scanner.anotherPass(flipped: true) }
                }
                .buttonStyle(.bordered)
                Button { naming = true } label: { Text("Finish").frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent).controlSize(.large)
            case .finishing:
                ProgressView("Finishing the capture…")
            case .reconstructing(let fraction):
                ProgressView("Building the 3D model — keep Jarvis open", value: fraction)
                Text("\(Int(fraction * 100))%").monospacedDigit()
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
