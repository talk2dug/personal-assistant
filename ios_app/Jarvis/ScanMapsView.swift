import CoreLocation
import SwiftUI
import UIKit

/// A rover map from a LiDAR scan: one on this device, or one Jarvis holds (scanned on the phone).
struct ScanMap: Identifiable, Hashable {
    let id: String
    let name: String
    let kind: ScanRecord.Kind
    let created: Date?
    let localFile: URL?
    let remotePath: String?
    let grid: ScanRecord.GridInfo?
    let latitude: Double?
    let longitude: Double?
    let northAligned: Bool

    /// The map's corners on the earth, when the scan was north-aligned and had a GPS fix at its start
    /// (the ARKit origin). Accuracy is the phone's GPS, a few metres.
    var footprint: [CLLocationCoordinate2D]? {
        guard northAligned, let lat = latitude, let lon = longitude, let g = grid else { return nil }
        let mPerDegLat = 111_320.0
        let mPerDegLon = 111_320.0 * cos(lat * .pi / 180)
        func at(_ x: Float, _ y: Float) -> CLLocationCoordinate2D {
            CLLocationCoordinate2D(latitude: lat + Double(y) / mPerDegLat, longitude: lon + Double(x) / mPerDegLon)
        }
        let x0 = g.originX, y0 = g.originY
        let x1 = x0 + Float(g.width) * g.resolution, y1 = y0 + Float(g.height) * g.resolution
        return [at(x0, y0), at(x1, y0), at(x1, y1), at(x0, y1)]
    }
}

/// Scans on this device plus those on Jarvis, newest first, without duplicates.
@MainActor
final class ScanMapLibrary: ObservableObject {
    @Published private(set) var maps: [ScanMap] = []
    @Published private(set) var note = ""

    func refresh() async {
        let store = ScanStore.shared
        store.load()
        var out: [ScanMap] = store.scans.filter { $0.files.contains("map.png") }.map { s in
            ScanMap(id: s.id, name: s.name, kind: s.kind, created: s.created, localFile: store.file("map.png", of: s),
                    remotePath: nil, grid: s.grid, latitude: s.latitude, longitude: s.longitude, northAligned: s.northAligned)
        }
        let localIDs = Set(out.map(\.id))
        do {
            let list = try await API.get("/api/headset/scans", as: RemoteList.self)
            for s in list.scans where s.files.contains(where: { $0.name == "map.png" }) && !localIDs.contains(s.phone_id ?? "") {
                out.append(ScanMap(id: s.id, name: s.name ?? s.id, kind: ScanRecord.Kind(rawValue: s.kind ?? "") ?? .area,
                                   created: s.created.flatMap { ISO8601DateFormatter().date(from: $0) }, localFile: nil,
                                   remotePath: "/api/headset/scans/\(s.id)/files/map.png", grid: s.grid,
                                   latitude: s.latitude, longitude: s.longitude, northAligned: s.northAligned ?? false))
            }
            note = ""
        } catch {
            note = "Only this iPad's scans: Jarvis's list didn't load (\(error.localizedDescription))."
        }
        maps = out.sorted { ($0.created ?? .distantPast) > ($1.created ?? .distantPast) }
    }

    func image(for map: ScanMap) async -> UIImage? {
        if let file = map.localFile { return UIImage(contentsOfFile: file.path) }
        guard let path = map.remotePath, let url = API.mediaURL(path),
              let (data, _) = try? await URLSession.shared.data(from: url) else { return nil }
        return UIImage(data: data)
    }

    private struct RemoteList: Decodable {
        let scans: [Remote]
    }
    private struct Remote: Decodable {
        let id: String
        let kind: String?
        let name: String?
        let created: String?
        let phone_id: String?
        let files: [File]
        let grid: ScanRecord.GridInfo?
        let latitude: Double?
        let longitude: Double?
        let northAligned: Bool?
        struct File: Decodable { let name: String }
    }
}

struct ScanMapsList: View {
    @ObservedObject var library: ScanMapLibrary
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                if !library.note.isEmpty { Text(library.note).font(.footnote).foregroundStyle(.orange) }
                if library.maps.isEmpty { Text("No rover maps yet. Scan a room or an outdoor area first.").foregroundStyle(.secondary) }
                ForEach(library.maps) { map in
                    NavigationLink(value: map) {
                        HStack {
                            Image(systemName: map.kind.symbol).frame(width: 28)
                            VStack(alignment: .leading) {
                                Text(map.name)
                                Text([map.created?.formatted(date: .abbreviated, time: .shortened),
                                      map.localFile == nil ? "on Jarvis" : "on this iPad",
                                      map.footprint == nil ? nil : "on the map"]
                                    .compactMap { $0 }.joined(separator: " · "))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
            .navigationTitle("LiDAR maps")
            .navigationDestination(for: ScanMap.self) { ScanMapDetail(map: $0, library: library) }
            .toolbar { Button("Done") { dismiss() } }
            .refreshable { await library.refresh() }
            .task { await library.refresh() }
        }
    }
}

struct ScanMapDetail: View {
    let map: ScanMap
    @ObservedObject var library: ScanMapLibrary
    @State private var image: UIImage?

    var body: some View {
        VStack(spacing: 0) {
            if let image {
                ZoomableImage(image: image).background(Color(white: 0.8))
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            if let g = map.grid {
                Text(String(format: "%.0f × %.0f m at %.0f cm a cell. White clear, black blocked, grey unseen. %@",
                            Float(g.width) * g.resolution, Float(g.height) * g.resolution, g.resolution * 100,
                            map.northAligned ? "North is up." : "Up is the way the scan started."))
                    .font(.footnote).foregroundStyle(.secondary).padding()
            }
        }
        .navigationTitle(map.name)
        .navigationBarTitleDisplayMode(.inline)
        .task { image = await library.image(for: map) }
    }
}

/// Pinch and pan, with hard pixel edges (each pixel is a map cell).
struct ZoomableImage: UIViewRepresentable {
    let image: UIImage

    func makeUIView(context: Context) -> UIScrollView {
        let scroll = UIScrollView()
        scroll.delegate = context.coordinator
        scroll.maximumZoomScale = 40
        scroll.bouncesZoom = true
        let view = UIImageView(image: image)
        view.layer.magnificationFilter = .nearest
        view.frame = CGRect(origin: .zero, size: image.size)
        scroll.addSubview(view)
        scroll.contentSize = image.size
        context.coordinator.imageView = view
        return scroll
    }

    func updateUIView(_ scroll: UIScrollView, context: Context) {
        DispatchQueue.main.async {
            guard scroll.bounds.width > 0, image.size.width > 0 else { return }
            let fit = min(scroll.bounds.width / image.size.width, scroll.bounds.height / image.size.height)
            if scroll.minimumZoomScale != fit {
                scroll.minimumZoomScale = fit
                scroll.zoomScale = fit
            }
            context.coordinator.center(scroll)
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    final class Coordinator: NSObject, UIScrollViewDelegate {
        weak var imageView: UIImageView?
        func viewForZooming(in scrollView: UIScrollView) -> UIView? { imageView }
        func scrollViewDidZoom(_ scrollView: UIScrollView) { center(scrollView) }
        func center(_ s: UIScrollView) {
            let dx = max(0, (s.bounds.width - s.contentSize.width) / 2)
            let dy = max(0, (s.bounds.height - s.contentSize.height) / 2)
            s.contentInset = UIEdgeInsets(top: dy, left: dx, bottom: dy, right: dx)
        }
    }
}
