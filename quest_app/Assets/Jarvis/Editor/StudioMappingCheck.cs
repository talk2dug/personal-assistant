// Development check of the Studio coordinate contract (StudioBench.cs header), headless:
//   Unity.exe -batchmode -quit -projectPath quest_app -executeMethod StudioMappingCheck.Run
//             -studioGlb <path to a GLB from models3d.triangles_to_glb> -studioBbox x0,y0,z0,x1,y1,z1
// Loads the GLB with the same Meta loader the headset uses, parents it under a designRoot exactly as
// StudioBench does, and logs where it landed in bench-local space against where the bbox says.
using System;
using System.Globalization;
using System.IO;
using UnityEngine;

public static class StudioMappingCheck
{
    public static void Run()
    {
        var args = Environment.GetCommandLineArgs();
        string glb = null, bbox = null;
        for (var i = 0; i < args.Length - 1; i++)
        {
            if (args[i] == "-studioGlb") glb = args[i + 1];
            if (args[i] == "-studioBbox") bbox = args[i + 1];
        }
        var v = Array.ConvertAll(bbox.Split(','), s => float.Parse(s, CultureInfo.InvariantCulture));
        var bench = new GameObject("bench").transform;
        bench.SetPositionAndRotation(new Vector3(0.3f, 0.7f, 0.5f), Quaternion.Euler(0f, 37f, 0f));   // anywhere, any yaw
        var design = new GameObject("design").transform;
        design.SetParent(bench, false);
        design.localRotation = StudioBench.DesignRootRotation;
        var root = new OVRGLTFLoader(File.ReadAllBytes(glb)).LoadGLB(false).root;
        var holder = new GameObject("holder").transform;
        holder.SetParent(design, false);
        Debug.Log($"STUDIO-MAPPING loader root rotation {root.transform.localRotation.eulerAngles}");
        StudioBench.AttachModel(root.transform, holder);
        var first = true;
        var got = new Bounds();
        foreach (var mf in root.GetComponentsInChildren<MeshFilter>())
        {
            var mb = mf.sharedMesh.bounds;
            for (var i = 0; i < 8; i++)
            {
                var corner = mb.center + Vector3.Scale(mb.extents, new Vector3((i & 1) == 0 ? -1 : 1, (i & 2) == 0 ? -1 : 1, (i & 4) == 0 ? -1 : 1));
                var p = bench.InverseTransformPoint(mf.transform.TransformPoint(corner));
                if (first) { got = new Bounds(p, Vector3.zero); first = false; }
                else got.Encapsulate(p);
            }
        }
        var want = new Bounds(StudioBench.DesignToBench(new Vector3(v[0], v[1], v[2])), Vector3.zero);
        want.Encapsulate(StudioBench.DesignToBench(new Vector3(v[3], v[4], v[5])));
        var err = Mathf.Max((want.min - got.min).magnitude, (want.max - got.max).magnitude) * 1000f;
        // And the drag direction: moving +0.01 m along bench X and Z must read as design +10 X, +10 Y.
        var d = StudioBench.BenchToDesignDelta(new Vector3(0.01f, 0f, 0.02f));
        Debug.Log($"STUDIO-MAPPING want {want.min * 1000f:F2}..{want.max * 1000f:F2} got {got.min * 1000f:F2}..{got.max * 1000f:F2} " +
                  $"error {err:F3} mm {(err < 0.5f ? "OK" : "MISMATCH")}; bench (10,0,20) mm -> design delta {d:F1}");
    }
}
