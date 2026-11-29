import ARKit
import Foundation
import SceneKit
import simd

/// A triangle mesh in world space (metres, ARKit axes: y up).
struct MeshData {
    var vertices: [SIMD3<Float>] = []
    var faces: [UInt32] = []
    var triangleCount: Int { faces.count / 3 }
    var isEmpty: Bool { faces.isEmpty }

    /// Copies LiDAR mesh anchors out of ARKit into one world-space mesh.
    init(anchors: [ARMeshAnchor]) {
        for anchor in anchors {
            let g = anchor.geometry
            let base = UInt32(vertices.count)
            let vb = g.vertices
            let vp = vb.buffer.contents()
            vertices.reserveCapacity(vertices.count + vb.count)
            for i in 0..<vb.count {
                let p = vp.advanced(by: vb.offset + vb.stride * i).assumingMemoryBound(to: Float.self)
                let world = anchor.transform * SIMD4(p[0], p[1], p[2], 1)
                vertices.append(SIMD3(world.x, world.y, world.z))
            }
            let fb = g.faces
            let fp = fb.buffer.contents()
            let perFace = fb.indexCountPerPrimitive
            guard perFace == 3 else { continue }
            for i in 0..<(fb.count * 3) {
                let index: UInt32 = fb.bytesPerIndex == 4
                    ? fp.advanced(by: i * 4).assumingMemoryBound(to: UInt32.self).pointee
                    : UInt32(fp.advanced(by: i * 2).assumingMemoryBound(to: UInt16.self).pointee)
                faces.append(base + index)
            }
        }
    }

    init() {}

    var bounds: (min: SIMD3<Float>, max: SIMD3<Float>)? {
        guard var lo = vertices.first else { return nil }
        var hi = lo
        for v in vertices { lo = simd_min(lo, v); hi = simd_max(hi, v) }
        return (lo, hi)
    }

    // MARK: Writers

    /// Binary little-endian PLY: opens in MeshLab, CloudCompare, Blender, Open3D.
    func writePLY(to url: URL) throws {
        var data = Data()
        let header = """
        ply
        format binary_little_endian 1.0
        comment Jarvis LiDAR scan, metres, y up
        element vertex \(vertices.count)
        property float x
        property float y
        property float z
        element face \(triangleCount)
        property list uchar int vertex_indices
        end_header

        """
        data.append(header.data(using: .ascii)!)
        data.reserveCapacity(data.count + vertices.count * 12 + triangleCount * 13)
        for v in vertices {
            withUnsafeBytes(of: v.x.bitPattern.littleEndian) { data.append(contentsOf: $0) }
            withUnsafeBytes(of: v.y.bitPattern.littleEndian) { data.append(contentsOf: $0) }
            withUnsafeBytes(of: v.z.bitPattern.littleEndian) { data.append(contentsOf: $0) }
        }
        var i = 0
        while i + 2 < faces.count {
            data.append(3)
            for k in 0..<3 { withUnsafeBytes(of: Int32(faces[i + k]).littleEndian) { data.append(contentsOf: $0) } }
            i += 3
        }
        try data.write(to: url)
    }

    /// USDZ for the in-app preview (Quick Look) and for opening on the Mac or the Quest.
    func writeUSDZ(to url: URL) throws {
        let source = SCNGeometrySource(vertices: vertices.map { SCNVector3($0.x, $0.y, $0.z) })
        let element = SCNGeometryElement(indices: faces, primitiveType: .triangles)
        let geometry = SCNGeometry(sources: [source], elements: [element])
        let material = SCNMaterial()
        material.diffuse.contents = UIColor(white: 0.75, alpha: 1)
        material.isDoubleSided = true
        geometry.materials = [material]
        let scene = SCNScene()
        scene.rootNode.addChildNode(SCNNode(geometry: geometry))
        guard scene.write(to: url, options: nil, delegate: nil, progressHandler: nil) else {
            throw CocoaError(.fileWriteUnknown)
        }
    }

    // MARK: Printing

    /// Loads every mesh in a USDZ (Object Capture's model) into one mesh, in metres, y up.
    init(usdz url: URL) throws {
        let scene = try SCNScene(url: url)
        scene.rootNode.enumerateHierarchy { node, _ in
            guard let geometry = node.geometry,
                  let source = geometry.sources(for: .vertex).first,
                  source.usesFloatComponents, source.bytesPerComponent == 4, source.componentsPerVector >= 3
            else { return }
            let world = simd_float4x4(node.worldTransform)
            let base = UInt32(self.vertices.count)
            source.data.withUnsafeBytes { raw in
                for i in 0..<source.vectorCount {
                    let at = source.dataOffset + source.dataStride * i
                    let x = raw.load(fromByteOffset: at, as: Float.self)
                    let y = raw.load(fromByteOffset: at + 4, as: Float.self)
                    let z = raw.load(fromByteOffset: at + 8, as: Float.self)
                    let p = world * SIMD4(x, y, z, 1)
                    self.vertices.append(SIMD3(p.x, p.y, p.z))
                }
            }
            for element in geometry.elements where element.primitiveType == .triangles {
                let size = element.bytesPerIndex
                element.data.withUnsafeBytes { raw in
                    for i in 0..<(element.primitiveCount * 3) {
                        let index: UInt32
                        switch size {
                        case 1: index = UInt32(raw.load(fromByteOffset: i, as: UInt8.self))
                        case 2: index = UInt32(raw.loadUnaligned(fromByteOffset: i * 2, as: UInt16.self))
                        default: index = raw.loadUnaligned(fromByteOffset: i * 4, as: UInt32.self)
                        }
                        self.faces.append(base + index)
                    }
                }
            }
        }
        if faces.isEmpty { throw CocoaError(.fileReadCorruptFile) }
    }

    /// Binary STL ready for a slicer: millimetres, Z up, centred on the bed and resting on Z = 0.
    /// Returns the size in mm (x, y, z).
    @discardableResult
    func writeSTL(to url: URL) throws -> SIMD3<Float> {
        // y-up metres -> z-up millimetres
        let pts = vertices.map { SIMD3($0.x, -$0.z, $0.y) * 1000 }
        guard var lo = pts.first else { throw CocoaError(.fileWriteUnknown) }
        var hi = lo
        for p in pts { lo = simd_min(lo, p); hi = simd_max(hi, p) }
        let shift = SIMD3(-(lo.x + hi.x) / 2, -(lo.y + hi.y) / 2, -lo.z)

        var data = Data(count: 80)
        "Jarvis Object Capture, mm".data(using: .ascii).map { data.replaceSubrange(0..<$0.count, with: $0) }
        withUnsafeBytes(of: UInt32(triangleCount).littleEndian) { data.append(contentsOf: $0) }
        data.reserveCapacity(84 + triangleCount * 50)
        func put(_ v: SIMD3<Float>) {
            for f in [v.x, v.y, v.z] { withUnsafeBytes(of: f.bitPattern.littleEndian) { data.append(contentsOf: $0) } }
        }
        var i = 0
        while i + 2 < faces.count {
            let a = pts[Int(faces[i])] + shift, b = pts[Int(faces[i + 1])] + shift, c = pts[Int(faces[i + 2])] + shift
            let n = simd_cross(b - a, c - a)
            let len = simd_length(n)
            put(len > 0 ? n / len : .zero)
            put(a); put(b); put(c)
            data.append(contentsOf: [0, 0])
            i += 3
        }
        try data.write(to: url)
        return hi - lo
    }
}
