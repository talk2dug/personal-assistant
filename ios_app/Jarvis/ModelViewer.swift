import SceneKit
import SwiftUI

/// Reads the GLBs Jarvis serves (core/models3d.py triangles_to_glb: float positions and normals,
/// unsigned indices, one colour). Apple's frameworks don't read glTF, and every library format
/// (STL, 3MF, OBJ) reaches the app as one of these, so this small reader covers them all.
enum GLB {
    enum Failure: LocalizedError {
        case notGLB, missing(String)
        var errorDescription: String? {
            switch self {
            case .notGLB: return "That isn't a GLB model."
            case .missing(let what): return "The model is missing its \(what)."
            }
        }
    }

    static func node(from data: Data) throws -> SCNNode {
        guard data.count >= 20, data.prefix(4) == Data("glTF".utf8) else { throw Failure.notGLB }
        func u32(_ at: Int) -> Int { Int(data.withUnsafeBytes { $0.loadUnaligned(fromByteOffset: at, as: UInt32.self) }) }
        let jsonLength = u32(12)
        guard u32(16) == 0x4E4F_534A, data.count >= 20 + jsonLength else { throw Failure.missing("description") }
        guard let gltf = try JSONSerialization.jsonObject(with: data.subdata(in: 20..<(20 + jsonLength))) as? [String: Any]
        else { throw Failure.missing("description") }
        var bin = Data()
        let binHeader = 20 + jsonLength
        if data.count >= binHeader + 8 {
            let length = u32(binHeader)
            bin = data.subdata(in: (binHeader + 8)..<min(data.count, binHeader + 8 + length))
        }

        let accessors = gltf["accessors"] as? [[String: Any]] ?? []
        let views = gltf["bufferViews"] as? [[String: Any]] ?? []
        let materials = gltf["materials"] as? [[String: Any]] ?? []

        func slice(_ accessorIndex: Int) -> (data: Data, count: Int, componentType: Int, stride: Int)? {
            guard accessorIndex < accessors.count else { return nil }
            let a = accessors[accessorIndex]
            guard let v = a["bufferView"] as? Int, v < views.count else { return nil }
            let view = views[v]
            let viewStart = view["byteOffset"] as? Int ?? 0
            let start = viewStart + (a["byteOffset"] as? Int ?? 0)
            let end = viewStart + (view["byteLength"] as? Int ?? 0)
            guard start >= 0, start < end, end <= bin.count else { return nil }
            return (bin.subdata(in: start..<end), a["count"] as? Int ?? 0, a["componentType"] as? Int ?? 0,
                    view["byteStride"] as? Int ?? 0)
        }

        func material(_ index: Int?) -> SCNMaterial {
            let m = SCNMaterial()
            m.lightingModel = .physicallyBased
            var color: [Double] = [0.62, 0.66, 0.72, 1]
            if let index, index < materials.count,
               let pbr = materials[index]["pbrMetallicRoughness"] as? [String: Any],
               let c = pbr["baseColorFactor"] as? [Double], c.count >= 3 { color = c }
            m.diffuse.contents = UIColor(red: color[0], green: color[1], blue: color[2], alpha: 1)
            m.metalness.contents = 0.1
            m.roughness.contents = 0.6
            m.isDoubleSided = true
            return m
        }

        let root = SCNNode()
        for mesh in gltf["meshes"] as? [[String: Any]] ?? [] {
            for prim in mesh["primitives"] as? [[String: Any]] ?? [] {
                let attrs = prim["attributes"] as? [String: Int] ?? [:]
                guard let p = attrs["POSITION"].flatMap(slice), p.componentType == 5126 else { throw Failure.missing("shape") }
                var sources = [SCNGeometrySource(data: p.data, semantic: .vertex, vectorCount: p.count, usesFloatComponents: true,
                                                 componentsPerVector: 3, bytesPerComponent: 4, dataOffset: 0,
                                                 dataStride: p.stride == 0 ? 12 : p.stride)]
                if let n = attrs["NORMAL"].flatMap(slice), n.componentType == 5126 {
                    sources.append(SCNGeometrySource(data: n.data, semantic: .normal, vectorCount: n.count, usesFloatComponents: true,
                                                     componentsPerVector: 3, bytesPerComponent: 4, dataOffset: 0,
                                                     dataStride: n.stride == 0 ? 12 : n.stride))
                }
                let element: SCNGeometryElement
                if let i = (prim["indices"] as? Int).flatMap(slice) {
                    let size = i.componentType == 5125 ? 4 : i.componentType == 5123 ? 2 : 1
                    element = SCNGeometryElement(data: i.data, primitiveType: .triangles, primitiveCount: i.count / 3, bytesPerIndex: size)
                } else {
                    element = SCNGeometryElement(indices: (0..<UInt32(p.count)).map { $0 }, primitiveType: .triangles)
                }
                let geometry = SCNGeometry(sources: sources, elements: [element])
                geometry.materials = [material(prim["material"] as? Int)]
                root.addChildNode(SCNNode(geometry: geometry))
            }
        }
        if root.childNodes.isEmpty { throw Failure.missing("shape") }
        return root
    }
}

/// A model on a print bed: orbit with one finger, zoom with two. The model is stood on the bed and
/// centred, at real size (metres), so it reads against the 250 mm bed.
struct ModelViewer: UIViewRepresentable {
    let node: SCNNode?
    var bedMM: CGFloat = 250

    func makeUIView(context: Context) -> SCNView {
        let view = SCNView()
        view.backgroundColor = UIColor(white: 0.08, alpha: 1)
        view.allowsCameraControl = true
        view.autoenablesDefaultLighting = true
        view.antialiasingMode = .multisampling4X
        view.scene = SCNScene()
        return view
    }

    func updateUIView(_ view: SCNView, context: Context) {
        guard !context.coordinator.built || context.coordinator.shown !== node else { return }
        context.coordinator.built = true
        context.coordinator.shown = node
        let scene = SCNScene()
        let bed = bedMM / 1000
        let plate = SCNNode(geometry: SCNBox(width: bed, height: 0.002, length: bed, chamferRadius: 0.003))
        plate.geometry?.firstMaterial?.diffuse.contents = UIColor(white: 0.22, alpha: 1)
        plate.position = SCNVector3(0, -0.001, 0)
        scene.rootNode.addChildNode(plate)
        for k in stride(from: -bed / 2, through: bed / 2 + 0.0001, by: 0.025) {   // 25 mm grid
            for horizontal in [true, false] {
                let line = SCNNode(geometry: SCNBox(width: horizontal ? bed : 0.0006, height: 0.0002,
                                                    length: horizontal ? 0.0006 : bed, chamferRadius: 0))
                line.geometry?.firstMaterial?.diffuse.contents = UIColor(white: 0.35, alpha: 1)
                line.position = horizontal ? SCNVector3(0, 0.0002, Float(k)) : SCNVector3(Float(k), 0.0002, 0)
                scene.rootNode.addChildNode(line)
            }
        }
        var radius: Float = Float(bed) * 0.6
        if let node {
            let model = node.clone()
            let (lo, hi) = model.boundingBox
            model.position = SCNVector3(-(lo.x + hi.x) / 2, -lo.y, -(lo.z + hi.z) / 2)
            scene.rootNode.addChildNode(model)
            let size = max(hi.x - lo.x, hi.y - lo.y, hi.z - lo.z)
            radius = max(radius * 0.5, size * 1.8)
        }
        let camera = SCNNode()
        camera.camera = SCNCamera()
        camera.camera?.zNear = 0.001
        camera.camera?.zFar = 50
        camera.position = SCNVector3(radius * 0.7, radius * 0.6, radius * 0.9)
        camera.look(at: SCNVector3(0, radius * 0.15, 0))
        scene.rootNode.addChildNode(camera)
        view.scene = scene
        view.pointOfView = camera
    }

    func makeCoordinator() -> Coordinator { Coordinator() }
    final class Coordinator {
        var shown: SCNNode?
        var built = false
    }
}

extension SCNNode {
    /// Width, depth and height in millimetres (glTF / USDZ are y-up metres).
    var sizeMM: SIMD3<Float> {
        let (lo, hi) = boundingBox
        return SIMD3(hi.x - lo.x, hi.z - lo.z, hi.y - lo.y) * 1000
    }
}
