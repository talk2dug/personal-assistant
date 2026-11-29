import CoreGraphics
import Foundation
import ImageIO
import simd
import UniformTypeIdentifiers

/// A top-down map for the rovers, written as a ROS map_server pair (map.png + map.yaml) so any
/// planner can load it: white = free, black = occupied, grey = unknown, metres.
///
/// Map frame: x = ARKit x, y = -ARKit z. With ARKit's gravityAndHeading alignment (the Area scan)
/// that is x east, y north; otherwise +y is the way the phone faced when the scan started, and
/// meta.json carries the compass heading of that direction.
struct OccupancyGrid {
    enum Cell: UInt8 { case unknown, free, occupied }

    struct Params: Codable {
        var resolution: Float = 0.05
        /// Anything this far above the local ground is an obstacle (a curb, a cable cover, a step).
        var stepHeight: Float = 0.10
        /// Anything higher than this above the ground is overhead (a tabletop, branches) and the rovers fit under it.
        var clearance: Float = 0.60
    }

    let params: Params
    let resolution: Float
    let originX: Float
    let originY: Float
    let width: Int
    let height: Int
    var cells: [Cell]

    /// Room for the given map-frame bounds plus a margin. Very large areas get a coarser cell so
    /// the image stays under 4000 px a side.
    init(minX: Float, minY: Float, maxX: Float, maxY: Float, params: Params = Params()) {
        let pad: Float = 0.3
        let extent = max(maxX - minX, maxY - minY) + 2 * pad
        self.params = params
        resolution = max(params.resolution, extent / 4000)
        originX = minX - pad
        originY = minY - pad
        width = max(1, Int(((maxX - minX + 2 * pad) / resolution).rounded(.up)))
        height = max(1, Int(((maxY - minY + 2 * pad) / resolution).rounded(.up)))
        cells = Array(repeating: .unknown, count: width * height)
    }

    static func mapPoint(_ p: SIMD3<Float>) -> SIMD2<Float> { SIMD2(p.x, -p.z) }

    func cellIndex(_ m: SIMD2<Float>) -> Int? {
        let gx = Int(((m.x - originX) / resolution).rounded(.down))
        let gy = Int(((m.y - originY) / resolution).rounded(.down))
        guard gx >= 0, gy >= 0, gx < width, gy < height else { return nil }
        return gy * width + gx
    }

    var occupiedCount: Int { cells.reduce(0) { $0 + ($1 == .occupied ? 1 : 0) } }
    var freeCount: Int { cells.reduce(0) { $0 + ($1 == .free ? 1 : 0) } }
    /// Square metres seen (free or occupied).
    var mappedArea: Float { Float(occupiedCount + freeCount) * resolution * resolution }

    // MARK: From a LiDAR mesh

    /// Marks ground as free and anything between stepHeight and clearance above the local ground as
    /// occupied. "Local ground" is the lowest surface within ~15 cm, so slopes and uneven yards work
    /// and the top edge of a curb or drop-off reads as an obstacle.
    mutating func addMesh(_ mesh: MeshData) {
        let n = width * height
        var ground = [Float](repeating: .infinity, count: n)
        forEachSample(mesh) { c, y in if y < ground[c] { ground[c] = y } }

        let r = max(1, Int((0.15 / resolution).rounded(.up)))
        let local = Self.minFilter(ground, width: width, height: height, radius: r)

        var hits = [UInt16](repeating: 0, count: n)
        var floor = [Bool](repeating: false, count: n)
        let step = params.stepHeight, clear = params.clearance
        forEachSample(mesh) { c, y in
            let h = y - local[c]
            if h <= step { floor[c] = true }
            else if h < clear, hits[c] < .max { hits[c] += 1 }
        }
        for c in 0..<n {
            if hits[c] >= 2 { cells[c] = .occupied }
            else if floor[c], cells[c] == .unknown { cells[c] = .free }
        }
    }

    /// Calls `body(cell, heightY)` for points spread over every triangle at about the cell size, so
    /// big flat floor triangles still fill every cell they cover.
    private func forEachSample(_ mesh: MeshData, _ body: (Int, Float) -> Void) {
        let v = mesh.vertices
        let f = mesh.faces
        var i = 0
        while i + 2 < f.count {
            let a = v[Int(f[i])], b = v[Int(f[i + 1])], c = v[Int(f[i + 2])]
            i += 3
            let longest = max(simd_distance(a, b), simd_distance(b, c), simd_distance(c, a))
            // Half-cell spacing so no cell under the triangle is skipped by aliasing.
            let steps = min(400, max(1, Int((2 * longest / resolution).rounded(.up))))
            let ab = (b - a) / Float(steps), ac = (c - a) / Float(steps)
            for s in 0...steps {
                for t in 0...(steps - s) {
                    let p = a + Float(s) * ab + Float(t) * ac
                    if let cell = cellIndex(Self.mapPoint(p)) { body(cell, p.y) }
                }
            }
        }
    }

    private static func minFilter(_ input: [Float], width: Int, height: Int, radius: Int) -> [Float] {
        var rows = input
        for y in 0..<height {
            let base = y * width
            for x in 0..<width {
                var m = Float.infinity
                for k in max(0, x - radius)...min(width - 1, x + radius) { m = min(m, input[base + k]) }
                rows[base + x] = m
            }
        }
        var out = rows
        for x in 0..<width {
            for y in 0..<height {
                var m = Float.infinity
                for k in max(0, y - radius)...min(height - 1, y + radius) { m = min(m, rows[k * width + x]) }
                out[y * width + x] = m
            }
        }
        return out
    }

    // MARK: Drawing (RoomPlan's walls, doors and furniture)

    mutating func fill(polygon: [SIMD2<Float>], with value: Cell) {
        guard polygon.count >= 3 else { return }
        for gy in 0..<height {
            let y = originY + (Float(gy) + 0.5) * resolution
            var xs: [Float] = []
            for i in polygon.indices {
                let p = polygon[i], q = polygon[(i + 1) % polygon.count]
                if (p.y <= y) != (q.y <= y) {
                    xs.append(p.x + (y - p.y) / (q.y - p.y) * (q.x - p.x))
                }
            }
            xs.sort()
            var k = 0
            while k + 1 < xs.count {
                let from = max(0, Int(((xs[k] - originX) / resolution - 0.5).rounded(.up)))
                let to = min(width - 1, Int(((xs[k + 1] - originX) / resolution - 0.5).rounded(.down)))
                if from <= to { for gx in from...to { cells[gy * width + gx] = value } }
                k += 2
            }
        }
    }

    mutating func line(from a: SIMD2<Float>, to b: SIMD2<Float>, thickness: Float, with value: Cell) {
        let len = simd_distance(a, b)
        let steps = max(1, Int((len / (resolution * 0.5)).rounded(.up)))
        let half = max(resolution * 0.5, thickness * 0.5)
        let reach = Int((half / resolution).rounded(.up))
        for s in 0...steps {
            let p = a + (b - a) * (Float(s) / Float(steps))
            guard let c = cellIndex(p) else { continue }
            let cx = c % width, cy = c / width
            for dy in -reach...reach {
                for dx in -reach...reach {
                    let x = cx + dx, y = cy + dy
                    guard x >= 0, y >= 0, x < width, y < height else { continue }
                    let centre = SIMD2(originX + (Float(x) + 0.5) * resolution, originY + (Float(y) + 0.5) * resolution)
                    if simd_distance(centre, p) <= half { cells[y * width + x] = value }
                }
            }
        }
    }

    // MARK: Files

    /// map.png (row 0 = the north / far edge, as map_server expects) and map.yaml.
    func write(to folder: URL) throws {
        var pixels = [UInt8](repeating: 205, count: width * height)
        for gy in 0..<height {
            let row = (height - 1 - gy) * width
            for gx in 0..<width {
                switch cells[gy * width + gx] {
                case .free: pixels[row + gx] = 254
                case .occupied: pixels[row + gx] = 0
                case .unknown: break
                }
            }
        }
        guard let provider = CGDataProvider(data: Data(pixels) as CFData),
              let image = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8,
                                  bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                  bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                                  provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent),
              let dest = CGImageDestinationCreateWithURL(folder.appending(path: "map.png") as CFURL,
                                                         UTType.png.identifier as CFString, 1, nil)
        else { throw CocoaError(.fileWriteUnknown) }
        CGImageDestinationAddImage(dest, image, nil)
        guard CGImageDestinationFinalize(dest) else { throw CocoaError(.fileWriteUnknown) }

        let yaml = """
        image: map.png
        resolution: \(resolution)
        origin: [\(originX), \(originY), 0.0]
        negate: 0
        occupied_thresh: 0.65
        free_thresh: 0.196
        # Jarvis scan: step_height \(params.stepHeight) m, clearance \(params.clearance) m.
        # Obstacles are not inflated; add the rover's radius in the planner.

        """
        try yaml.write(to: folder.appending(path: "map.yaml"), atomically: true, encoding: .utf8)
    }

    var info: ScanRecord.GridInfo {
        .init(resolution: resolution, width: width, height: height, originX: originX, originY: originY,
              mappedM2: mappedArea, stepHeight: params.stepHeight, clearance: params.clearance)
    }
}
