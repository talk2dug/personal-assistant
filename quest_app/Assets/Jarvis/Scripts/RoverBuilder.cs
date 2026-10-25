// The rover builder: Actobotics parts on a workbench in front of him, bolted together hole to hole
// (Jack, 2026-10-13: "a 3D model builder using Actobotics parts ... I want this to live in the
// quest" -- first a hybrid, Mantis suspension on a plain rectangular body).
//
// Parts come from Jarvis (/api/headset/rover/parts/<n>/model.glb + connectors.json, converted from
// ServoCity's STEP files by scripts/actobotics_convert.py). Grab a part and bring one of its holes to a
// hole on another part: it snaps -- axes lined up, faces together, then turned about that hole to
// whichever angle lines up the MOST other holes (the way the Actobotics pattern really fits). Let go
// and every hole pair that lines up becomes a joint: one hole = a pivot (one screw can't hold an
// angle), several = a bolted joint. Jarvis works out the BOM, screw lengths and which holes each
// printed part needs (assistant/core/rover.py).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class RoverBuilder : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;
    /// The nearest of his white mats (MatManager), to build on; null when none is set up.
    public Func<Vector3, MatManager.Mat> NearestMat;
    public bool Visible => _root != null;
    MatManager.Mat _mat;

    const float SnapReach = 0.015f;          // a hole end this close to another starts a snap
    const float SnapRelease = 0.03f;         // ...and the hand must pull this far off to break it
    const float Coincide = 0.0015f;          // hole ends this close after a snap are lined up
    const float AxisTolerance = 0.906f;      // cos 25°
    const int RollSteps = 24;                // try every 15° about the snapped hole
    const int MaxJointsPerPair = 4;          // a real joint uses a few screws, not every hole

    static readonly (string label, string query)[] Shelves =
    {
        ("Channel", "channel"), ("Beams", "beam"), ("Mounts", "mount"), ("Brackets", "bracket"),
        ("Plates", "plate"), ("Hubs", "hub"), ("Shocks", "shock"), ("Wheels", "wheel"),
    };

    class Conn
    {
        public int id;
        public string kind;
        public Vector3 a, b;                 // the two ends, in the part's own frame
        public bool Screw => kind == "clearance" || kind == "tapped" || kind == "midpoint";
        public bool Shaft => kind == "bore" || kind == "quarter";
    }

    class Placed
    {
        public string id, part, name;
        public Transform t;
        public Conn[] conns;
    }

    struct End
    {
        public Placed p;
        public Conn c;
        public Vector3 pos, axis;
    }

    class Joint
    {
        public string a, b, type;
        public int ah, bh;
    }

    // Loaded parts: one hidden template per part number, cloned for every copy placed.
    readonly Dictionary<string, (GameObject model, Conn[] conns, string name)> _cache = new Dictionary<string, (GameObject, Conn[], string)>();
    readonly HashSet<string> _loading = new HashSet<string>();
    Transform _templates;

    Transform _root, _bench, _shelfRoot;
    TextMesh _title, _status;
    readonly List<Placed> _placed = new List<Placed>();
    readonly List<Joint> _joints = new List<Joint>();
    readonly Stack<string> _undo = new Stack<string>();
    Placed _held, _selected;
    End? _snapTo;
    Conn _snapFrom;
    int _snapEnd;
    Dictionary<Vector3Int, List<End>> _grid;
    string _designId = "", _designName = "Mantis hybrid";
    int _nextId = 1;
    JArray _list = new JArray();
    int _page;
    string _shelfMode = "Channel";

    // --- opening ---------------------------------------------------------------------------------

    public void Open()
    {
        if (Visible) return;
        if (_templates == null)
        {
            _templates = new GameObject("RoverTemplates").transform;
            _templates.gameObject.SetActive(false);
        }
        _root = new GameObject("RoverBuilder").transform;
        // On one of his white mats if one's nearby: the pad is the bench, and its buttons lie on it.
        _mat = NearestMat?.Invoke(head.position);
        if (_mat != null)
        {
            _root.SetParent(_mat.anchor, false);
            _root.localPosition = Vector3.zero;
            _root.localRotation = Quaternion.identity;
        }
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            // Within arm's reach (about 0.55 m): you build it with your hands, not a pointer.
            _root.SetPositionAndRotation(head.position + flat * 0.5f + Vector3.down * 0.42f, Quaternion.LookRotation(flat, Vector3.up));
        }
        _bench = Ui.Node(_root, "bench", Vector3.zero);
        BuildUi();
        ShowShelf("Channel");
    }

    public void Close()
    {
        if (_root != null) Destroy(_root.gameObject);
        _root = null;
        _placed.Clear();
        _joints.Clear();
        _undo.Clear();
        _held = _selected = null;
    }

    void BuildUi()
    {
        Transform strip;
        if (_mat == null)
        {
            // The work surface: a thin dark plate, the size of a big rover's footprint.
            var plate = GameObject.CreatePrimitive(PrimitiveType.Cube);
            plate.name = "worksurface";
            Destroy(plate.GetComponent<Collider>());
            plate.transform.SetParent(_root, false);
            plate.transform.localPosition = new Vector3(0f, -0.004f, 0f);
            plate.transform.localScale = new Vector3(0.6f, 0.004f, 0.45f);
            var r = plate.GetComponent<Renderer>();
            r.sharedMaterial = Ui.PanelBackMat != null ? Ui.PanelBackMat : Ui.PanelMat;
            Ui.SetColor(r, new Color(0.05f, 0.08f, 0.11f, 0.85f));
            // The shelf to his left; the action strip along the front edge, tilted up at him.
            _shelfRoot = Ui.Node(_root, "shelf", new Vector3(-0.36f, 0.2f, -0.1f), Quaternion.Euler(10f, -35f, 0f));
            strip = Ui.Node(_root, "actions", new Vector3(0f, 0.02f, -0.27f), Quaternion.Euler(35f, 0f, 0f));
        }
        else
        {
            // On a mat: the white pad itself is the bench (seen through passthrough). The action
            // buttons lie flat on its front edge, a few mm above the pad, so a press is his finger
            // meeting the real mat. The shelf stands at the back-left corner.
            var half = _mat.size * 0.5f;
            _shelfRoot = Ui.Node(_root, "shelf", new Vector3(-half.x + 0.16f, 0.22f, half.y - 0.02f), Quaternion.Euler(-8f, -20f, 0f));
            strip = Ui.Node(_root, "actions", new Vector3(0f, 0.003f, -half.y + 0.06f), Quaternion.Euler(90f, 0f, 0f));
        }
        var shelfBg = Ui.Quad(_shelfRoot, "bg", Vector3.zero, new Vector2(0.36f, 0.5f), Ui.Bg, order: 0);
        Remember(Ui.MakeGrabbable(shelfBg, _shelfRoot), "shelf");
        _title = Ui.Label(_shelfRoot, "Parts", new Vector3(-0.17f, 0.24f, -0.002f), 0.018f, Ui.Text);
        Ui.Quad(strip, "bg", Vector3.zero, new Vector2(0.62f, 0.1f), Ui.Bg, order: 0);
        // A grip at its left end: the buttons cover the bar, so this is what he pinches to move it.
        // (Set 3.5 cm clear of Undo, so a fingertip going for the grip doesn't press it on the way.)
        Remember(Ui.MakeGrabbable(Ui.Handle(strip, new Vector3(-0.31f - 0.045f, 0f, 0f), 0.1f), strip), "actions");
        _status = Ui.Label(strip, "", new Vector3(-0.3f, 0.045f, -0.002f), 0.013f, Ui.Dim);
        var x = -0.3f;
        void B(string label, Action a, float w)
        {
            Ui.Button(strip, label, new Vector3(x + w * 0.5f, -0.02f, -0.002f), new Vector2(w, 0.04f), a, Ui.BgLight, 0.016f);
            x += w + 0.006f;
        }
        B("Undo", Undo, 0.06f);
        B("Remove", RemoveSelected, 0.08f);
        B("Pivot", TogglePivot, 0.065f);
        B("Save", () => StartCoroutine(Save()), 0.06f);
        B("Designs", () => StartCoroutine(ShowDesigns()), 0.085f);
        B("BOM", () => StartCoroutine(ShowBom()), 0.055f);
        B("New", NewDesign, 0.055f);
        B("×", Close, 0.04f);
        UpdateStatus();
    }

    /// Where he last put this panel (the shelf, the action strip), relative to the bench: it goes
    /// back there next time instead of in his way again. One spot on the plain bench, one on a mat.
    void Remember(Grabbable g, string name)
    {
        var panel = g.target;
        var key = "jarvis_rover_" + name + (_mat == null ? "_bench" : "_mat");
        var v = PlayerPrefs.GetString(key, "").Split(',');
        if (v.Length == 7)
        {
            var f = new float[7];
            for (var i = 0; i < 7; i++)
                float.TryParse(v[i], NumberStyles.Float, CultureInfo.InvariantCulture, out f[i]);
            panel.localPosition = new Vector3(f[0], f[1], f[2]);
            panel.localRotation = new Quaternion(f[3], f[4], f[5], f[6]);
        }
        g.OnPlanted += _ =>
        {
            if (_root == null || panel.parent != _root) return;
            var lp = panel.localPosition;
            var lr = panel.localRotation;
            PlayerPrefs.SetString(key, string.Join(",", new[] { lp.x, lp.y, lp.z, lr.x, lr.y, lr.z, lr.w }
                .Select(x => x.ToString("R", CultureInfo.InvariantCulture))));
            PlayerPrefs.Save();
        };
    }

    void ClearShelf()
    {
        for (var i = _shelfRoot.childCount - 1; i >= 0; i--)
        {
            var c = _shelfRoot.GetChild(i);
            if (c.name != "bg" && c.GetComponent<TextMesh>() != _title) Destroy(c.gameObject);
        }
    }

    void ShelfTabs()
    {
        for (var i = 0; i < Shelves.Length; i++)
        {
            var (label, _) = Shelves[i];
            var col = i % 4;
            var row = i / 4;
            Ui.Button(_shelfRoot, label, new Vector3(-0.13f + col * 0.087f, 0.19f - row * 0.042f, -0.002f),
                      new Vector2(0.083f, 0.036f), () => ShowShelf(label),
                      label == _shelfMode ? Ui.Accent : Ui.BgLight, 0.013f);
        }
    }

    public void ShowShelf(string label)
    {
        _shelfMode = label;
        var q = Shelves.FirstOrDefault(s => s.label == label).query ?? label;
        StartCoroutine(LoadShelf(q));
    }

    /// Voice: "find part 18 inch channel".
    public void Find(string words)
    {
        if (!Visible) Open();
        _shelfMode = "Found";
        StartCoroutine(LoadShelf(words));
    }

    IEnumerator LoadShelf(string query)
    {
        var req = Get($"/api/headset/rover/parts?limit=200&q={UnityWebRequest.EscapeURL(query)}");
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _title.text = "Couldn't reach Jarvis's part library";
            yield break;
        }
        _list = (JArray)JObject.Parse(req.downloadHandler.text)["parts"];
        _page = 0;
        DrawShelf();
    }

    void DrawShelf()
    {
        ClearShelf();
        ShelfTabs();
        const int perPage = 8;
        var pages = Mathf.Max(1, (_list.Count + perPage - 1) / perPage);
        _title.text = $"{_shelfMode}  ·  {_list.Count} parts";
        for (var i = 0; i < perPage; i++)
        {
            var n = _page * perPage + i;
            if (n >= _list.Count) break;
            var p = _list[n];
            var label = $"{Ui.Clip((string)p["name"], 34)}\n{p["part"]}  ·  {p["class"]}";
            var part = (string)p["part"];
            Ui.Button(_shelfRoot, label, new Vector3(0f, 0.1f - i * 0.04f, -0.002f), new Vector2(0.34f, 0.036f),
                      () => Add(part), Ui.BgLight, 0.011f);
        }
        Ui.Button(_shelfRoot, "‹", new Vector3(-0.14f, -0.225f, -0.002f), new Vector2(0.05f, 0.035f),
                  () => { _page = Mathf.Max(0, _page - 1); DrawShelf(); }, Ui.BgLight, 0.02f);
        Ui.Label(_shelfRoot, $"{_page + 1} / {pages}", new Vector3(-0.03f, -0.215f, -0.002f), 0.013f, Ui.Dim);
        Ui.Button(_shelfRoot, "›", new Vector3(0.14f, -0.225f, -0.002f), new Vector2(0.05f, 0.035f),
                  () => { _page = Mathf.Min(pages - 1, _page + 1); DrawShelf(); }, Ui.BgLight, 0.02f);
    }

    // --- parts -----------------------------------------------------------------------------------

    UnityWebRequest Get(string path)
    {
        var req = UnityWebRequest.Get(Http() + path);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 60;
        return req;
    }

    IEnumerator Ensure(string part)
    {
        if (_cache.ContainsKey(part)) yield break;
        if (_loading.Contains(part))
        {
            while (_loading.Contains(part)) yield return null;
            yield break;
        }
        _loading.Add(part);
        var c = Get($"/api/headset/rover/parts/{part}/connectors.json");
        var m = Get($"/api/headset/rover/parts/{part}/model.glb");
        var meta = Get($"/api/headset/rover/parts/{part}/meta.json");
        yield return c.SendWebRequest();
        yield return m.SendWebRequest();
        yield return meta.SendWebRequest();
        try
        {
            if (c.result != UnityWebRequest.Result.Success || m.result != UnityWebRequest.Result.Success)
            {
                Debug.LogWarning($"[Jarvis] rover part {part}: couldn't load ({c.responseCode}/{m.responseCode})");
                yield break;
            }
            var conns = new List<Conn>();
            foreach (var j in JObject.Parse(c.downloadHandler.text)["connectors"])
            {
                var kind = (string)j["kind"];
                if (kind == "other") continue;
                // glTF -> Unity: the Meta loader mirrors X (OVRGLTFLoader.GLTFToUnitySpace).
                conns.Add(new Conn { id = (int)j["id"], kind = kind, a = FromGltf(j["p0"]), b = FromGltf(j["p1"]) });
            }
            var loader = new OVRGLTFLoader(m.downloadHandler.data);
            if (Ui.ModelMat != null) loader.SetModelShader(Ui.ModelMat.shader);
            var model = loader.LoadGLB(false).root;
            model.transform.SetParent(_templates, false);
            var name = meta.result == UnityWebRequest.Result.Success ? (string)JObject.Parse(meta.downloadHandler.text)["name"] : part;
            _cache[part] = (model, conns.ToArray(), name);
        }
        finally
        {
            _loading.Remove(part);
        }
    }

    static Vector3 FromGltf(JToken p) => new Vector3(-(float)p[0], (float)p[1], (float)p[2]);

    /// Add a part to the bench (from the shelf, or "rover_add:<part>").
    public void Add(string part) => StartCoroutine(AddRoutine(part, null, Quaternion.identity, null));

    IEnumerator AddRoutine(string part, Vector3? localPos, Quaternion localRot, string id)
    {
        yield return Ensure(part);
        if (_root == null || !_cache.ContainsKey(part)) yield break;
        if (id == null) PushUndo();
        var (model, conns, name) = _cache[part];
        var go = new GameObject($"part {part}");
        go.transform.SetParent(_bench, false);
        var clone = Instantiate(model, go.transform, false);
        clone.SetActive(true);
        if (localPos.HasValue)
        {
            go.transform.localPosition = localPos.Value;
            go.transform.localRotation = localRot;
        }
        else
        {
            // A new part lies flat on the bench, the way you'd set it down: longest side along the
            // bench, thinnest side down (STEP files come in any orientation -- the 18" channel stood on end).
            var lb = LocalBounds(go.transform);
            go.transform.localRotation = LieFlat(lb.size);
            var lowest = float.MaxValue;
            for (var i = 0; i < 8; i++)
            {
                var corner = lb.center + Vector3.Scale(lb.extents, new Vector3((i & 1) == 0 ? -1 : 1, (i & 2) == 0 ? -1 : 1, (i & 4) == 0 ? -1 : 1));
                lowest = Mathf.Min(lowest, (go.transform.localRotation * corner).y);
            }
            go.transform.localPosition = new Vector3(0.12f * ((_placed.Count % 3) - 1), -lowest + 0.002f, -0.05f + 0.04f * (_placed.Count % 3));
        }
        var p = new Placed { id = id ?? $"p{_nextId++}", part = part, name = name, t = go.transform, conns = conns };
        if (id != null && id.StartsWith("p") && int.TryParse(id.Substring(1), out var n)) _nextId = Mathf.Max(_nextId, n + 1);
        Grabbable(p);
        _placed.Add(p);
        _selected = p;
        UpdateStatus();
    }

    void Grabbable(Placed p)
    {
        var bounds = LocalBounds(p.t);
        var box = p.t.gameObject.AddComponent<BoxCollider>();
        box.center = bounds.center;
        box.size = Vector3.Max(bounds.size, Vector3.one * 0.01f);
        p.t.gameObject.layer = Ui.Layer;
        var g = p.t.gameObject.AddComponent<Grabbable>();
        g.target = p.t;
        g.followHand = true;
        g.scalable = false;
        g.Constrain = free => Snap(p, free);
        g.OnGrabbed += _ => BeginHold(p);
        g.OnPlanted += _ => EndHold(p);
    }

    /// The rotation that puts a part's longest side along the bench (x), its thinnest side up (y).
    static Quaternion LieFlat(Vector3 size)
    {
        var order = new[] { 0, 1, 2 }.OrderByDescending(i => size[i]).ToArray();   // longest, middle, thinnest
        var images = new Vector3[3];
        images[order[0]] = Vector3.right;
        images[order[2]] = Vector3.up;
        images[order[1]] = Vector3.forward;
        if (Vector3.Dot(Vector3.Cross(images[0], images[1]), images[2]) < 0f)
            images[order[1]] = -images[order[1]];                                     // keep it a rotation, not a mirror
        return Quaternion.LookRotation(images[2], images[1]);
    }

    static Bounds LocalBounds(Transform t)
    {
        var first = true;
        var b = new Bounds();
        foreach (var mf in t.GetComponentsInChildren<MeshFilter>())
        {
            if (mf.sharedMesh == null) continue;
            var mb = mf.sharedMesh.bounds;
            for (var i = 0; i < 8; i++)
            {
                var corner = mb.center + Vector3.Scale(mb.extents, new Vector3((i & 1) == 0 ? -1 : 1, (i & 2) == 0 ? -1 : 1, (i & 4) == 0 ? -1 : 1));
                var p = t.InverseTransformPoint(mf.transform.TransformPoint(corner));
                if (first) { b = new Bounds(p, Vector3.zero); first = false; }
                else b.Encapsulate(p);
            }
        }
        return b;
    }

    // --- snapping --------------------------------------------------------------------------------

    void BeginHold(Placed p)
    {
        PushUndo();
        _held = _selected = p;
        _snapTo = null;
        // Joints on this part come off while it moves; they're rebuilt where it's planted.
        _joints.RemoveAll(j => j.a == p.id || j.b == p.id);
        // Every hole end on every OTHER part, in a 2 cm grid, for quick lookups.
        _grid = new Dictionary<Vector3Int, List<End>>();
        foreach (var o in _placed)
        {
            if (o == p) continue;
            foreach (var c in o.conns)
            {
                var a = o.t.TransformPoint(c.a);
                var b = o.t.TransformPoint(c.b);
                var axis = (b - a).normalized;
                AddEnd(new End { p = o, c = c, pos = a, axis = axis });
                AddEnd(new End { p = o, c = c, pos = b, axis = axis });
            }
        }
        UpdateStatus();
    }

    void AddEnd(End e)
    {
        var k = Cell(e.pos);
        if (!_grid.TryGetValue(k, out var list)) _grid[k] = list = new List<End>();
        list.Add(e);
    }

    static Vector3Int Cell(Vector3 p) => new Vector3Int(Mathf.FloorToInt(p.x / 0.02f), Mathf.FloorToInt(p.y / 0.02f), Mathf.FloorToInt(p.z / 0.02f));

    IEnumerable<End> Near(Vector3 p)
    {
        var c = Cell(p);
        for (var dx = -1; dx <= 1; dx++)
        for (var dy = -1; dy <= 1; dy++)
        for (var dz = -1; dz <= 1; dz++)
            if (_grid.TryGetValue(c + new Vector3Int(dx, dy, dz), out var list))
                foreach (var e in list) yield return e;
    }

    static bool Compatible(Conn a, Conn b) => (a.Screw && b.Screw) || (a.Shaft && b.Shaft);

    Pose Snap(Placed p, Pose free)
    {
        if (_grid == null || _grid.Count == 0) return free;
        // Still near the last snap? Keep it (no flicker as the hand wobbles).
        if (_snapTo.HasValue)
        {
            var kept = Align(p, free, _snapFrom, _snapEnd, _snapTo.Value);
            if (Vector3.Distance(kept.position, free.position) < SnapRelease) return kept;
            _snapTo = null;
        }
        // Find the closest compatible hole-end pair.
        var best = float.MaxValue;
        End target = default;
        Conn from = null;
        var fromEnd = 0;
        foreach (var c in p.conns)
        {
            if (!c.Screw && !c.Shaft) continue;
            var axis = (free.rotation * (c.b - c.a)).normalized;
            for (var e = 0; e < 2; e++)
            {
                var w = free.position + free.rotation * (e == 0 ? c.a : c.b);
                foreach (var t in Near(w))
                {
                    if (!Compatible(c, t.c) || Mathf.Abs(Vector3.Dot(axis, t.axis)) < AxisTolerance) continue;
                    var d = Vector3.Distance(w, t.pos);
                    if (d < SnapReach && d < best)
                    {
                        best = d;
                        target = t;
                        from = c;
                        fromEnd = e;
                    }
                }
            }
        }
        if (from == null) return free;
        _snapTo = target;
        _snapFrom = from;
        _snapEnd = fromEnd;
        return Align(p, free, from, fromEnd, target);
    }

    /// Put hole `from` (end fromEnd) on the target hole end, axes lined up, then turn about the
    /// target's axis to the angle that lines up the most other holes (ties: nearest the hand's).
    Pose Align(Placed p, Pose free, Conn from, int fromEnd, End target)
    {
        var heldAxis = free.rotation * (from.b - from.a).normalized;
        var sign = Vector3.Dot(heldAxis, target.axis) >= 0 ? 1f : -1f;
        var baseRot = Quaternion.FromToRotation(heldAxis, target.axis * sign) * free.rotation;
        var local = fromEnd == 0 ? from.a : from.b;
        var bestScore = -1;
        var bestAngle = float.MaxValue;
        var bestPose = free;
        for (var k = 0; k < RollSteps; k++)
        {
            var ang = k * 360f / RollSteps;
            var rot = Quaternion.AngleAxis(ang, target.axis) * baseRot;
            var pos = target.pos - rot * local;
            var score = 0;
            var checkedEnds = 0;
            foreach (var c in p.conns)
            {
                if (!c.Screw && !c.Shaft) continue;
                if (++checkedEnds > 160) break;
                var w = pos + rot * c.a;
                var w2 = pos + rot * c.b;
                foreach (var t in Near(w))
                    if (Compatible(c, t.c) && (Vector3.Distance(w, t.pos) < Coincide || Vector3.Distance(w2, t.pos) < Coincide)) { score++; break; }
            }
            var turn = Quaternion.Angle(rot, free.rotation);
            if (score > bestScore || (score == bestScore && turn < bestAngle))
            {
                bestScore = score;
                bestAngle = turn;
                bestPose = new Pose(pos, rot);
            }
        }
        return bestPose;
    }

    void EndHold(Placed p)
    {
        _held = null;
        if (_snapTo.HasValue) MakeJoints(p);
        _snapTo = null;
        _grid = null;
        UpdateStatus();
    }

    /// Every hole of this part that now lines up with a hole on another part -- a few per part pair.
    void MakeJoints(Placed p)
    {
        var byOther = new Dictionary<Placed, List<(Conn mine, End theirs)>>();
        foreach (var c in p.conns)
        {
            if (!c.Screw && !c.Shaft) continue;
            var axis = (p.t.rotation * (c.b - c.a)).normalized;
            foreach (var w in new[] { p.t.TransformPoint(c.a), p.t.TransformPoint(c.b) })
            foreach (var t in Near(w))
            {
                if (!Compatible(c, t.c) || Vector3.Distance(w, t.pos) > Coincide || Mathf.Abs(Vector3.Dot(axis, t.axis)) < 0.99f) continue;
                if (!byOther.TryGetValue(t.p, out var list)) byOther[t.p] = list = new List<(Conn, End)>();
                if (!list.Any(x => x.mine == c)) list.Add((c, t));
            }
        }
        foreach (var kv in byOther)
        {
            var pairs = kv.Value;
            var shafts = pairs.Where(x => x.mine.Shaft).ToList();
            var screws = SpreadOut(pairs.Where(x => x.mine.Screw).ToList(), p);
            var type = screws.Count == 1 && shafts.Count == 0 ? "pivot" : "bolt";
            foreach (var (mine, theirs) in screws)
                _joints.Add(new Joint { a = p.id, ah = mine.id, b = theirs.p.id, bh = theirs.c.id, type = type });
            foreach (var (mine, theirs) in shafts.Take(1))
                _joints.Add(new Joint { a = p.id, ah = mine.id, b = theirs.p.id, bh = theirs.c.id, type = "shaft" });
        }
        Debug.Log($"[Jarvis] rover: {p.part} planted with {_joints.Count(j => j.a == p.id)} joint(s)");
    }

    /// Up to MaxJointsPerPair holes, as far apart as possible (the corners of the overlap).
    static List<(Conn, End)> SpreadOut(List<(Conn mine, End theirs)> pairs, Placed p)
    {
        if (pairs.Count <= MaxJointsPerPair) return pairs.Select(x => ((Conn)x.mine, x.theirs)).ToList();
        var chosen = new List<(Conn mine, End theirs)> { pairs[0] };
        while (chosen.Count < MaxJointsPerPair)
        {
            var next = pairs.Where(x => !chosen.Contains(x))
                            .OrderByDescending(x => chosen.Min(y => Vector3.Distance(x.mine.a, y.mine.a))).First();
            chosen.Add(next);
        }
        return chosen.Select(x => ((Conn)x.mine, x.theirs)).ToList();
    }

    // --- editing ---------------------------------------------------------------------------------

    void TogglePivot()
    {
        if (_selected == null) return;
        PushUndo();
        foreach (var j in _joints.Where(j => j.a == _selected.id || j.b == _selected.id))
            j.type = j.type == "pivot" ? "bolt" : "pivot";
        UpdateStatus();
    }

    void RemoveSelected()
    {
        if (_selected == null) return;
        PushUndo();
        _joints.RemoveAll(j => j.a == _selected.id || j.b == _selected.id);
        _placed.Remove(_selected);
        Destroy(_selected.t.gameObject);
        _selected = _placed.LastOrDefault();
        UpdateStatus();
    }

    void NewDesign()
    {
        PushUndo();
        foreach (var p in _placed) Destroy(p.t.gameObject);
        _placed.Clear();
        _joints.Clear();
        _designId = "";
        _designName = "Rover " + DateTime.Now.ToString("MMdd HHmm");
        _selected = null;
        UpdateStatus();
    }

    void PushUndo()
    {
        _undo.Push(Serialize().ToString(Formatting.None));
        if (_undo.Count > 50) { var keep = _undo.Take(50).Reverse().ToList(); _undo.Clear(); foreach (var s in keep) _undo.Push(s); }
    }

    void Undo()
    {
        if (_undo.Count == 0) return;
        StartCoroutine(Restore(JObject.Parse(_undo.Pop())));
    }

    JObject Serialize()
    {
        var parts = new JArray();
        foreach (var p in _placed)
        {
            var lp = p.t.localPosition;
            var lr = p.t.localRotation;
            parts.Add(new JObject
            {
                ["id"] = p.id, ["part"] = p.part,
                ["pos"] = new JArray(lp.x, lp.y, lp.z), ["rot"] = new JArray(lr.x, lr.y, lr.z, lr.w),
            });
        }
        var joints = new JArray(_joints.Select(j => new JObject { ["a"] = j.a, ["a_hole"] = j.ah, ["b"] = j.b, ["b_hole"] = j.bh, ["type"] = j.type }));
        return new JObject { ["name"] = _designName, ["parts"] = parts, ["joints"] = joints };
    }

    IEnumerator Restore(JObject d)
    {
        foreach (var p in _placed) Destroy(p.t.gameObject);
        _placed.Clear();
        _joints.Clear();
        _designName = (string)d["name"] ?? _designName;
        foreach (var p in d["parts"] ?? new JArray())
        {
            var pos = p["pos"];
            var rot = p["rot"];
            yield return AddRoutine((string)p["part"], new Vector3((float)pos[0], (float)pos[1], (float)pos[2]),
                                    new Quaternion((float)rot[0], (float)rot[1], (float)rot[2], (float)rot[3]), (string)p["id"]);
        }
        foreach (var j in d["joints"] ?? new JArray())
            _joints.Add(new Joint { a = (string)j["a"], ah = (int)j["a_hole"], b = (string)j["b"], bh = (int)j["b_hole"], type = (string)j["type"] ?? "bolt" });
        UpdateStatus();
    }

    // --- Jarvis: save, load, BOM -----------------------------------------------------------------

    public IEnumerator Save()
    {
        if (string.IsNullOrEmpty(_designId))
            _designId = System.Text.RegularExpressions.Regex.Replace(_designName.ToLowerInvariant(), "[^a-z0-9]+", "-").Trim('-');
        var body = System.Text.Encoding.UTF8.GetBytes(Serialize().ToString(Formatting.None));
        var req = new UnityWebRequest($"{Http()}/api/headset/rover/designs/{_designId}", "PUT")
        {
            uploadHandler = new UploadHandlerRaw(body), downloadHandler = new DownloadHandlerBuffer(), timeout = 30,
        };
        req.SetRequestHeader("Content-Type", "application/json");
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        yield return req.SendWebRequest();
        if (_status != null)
            _status.text = req.result == UnityWebRequest.Result.Success ? $"Saved \"{_designName}\"" : "Couldn't save: " + Ui.Clip(req.downloadHandler.text, 50);
    }

    IEnumerator ShowDesigns()
    {
        var req = Get("/api/headset/rover/designs");
        yield return req.SendWebRequest();
        if (_root == null || req.result != UnityWebRequest.Result.Success) yield break;
        ClearShelf();
        ShelfTabs();
        _shelfMode = "Designs";
        var list = (JArray)JObject.Parse(req.downloadHandler.text)["designs"];
        _title.text = $"Designs  ·  {list.Count}";
        for (var i = 0; i < Mathf.Min(8, list.Count); i++)
        {
            var d = list[i];
            var id = (string)d["id"];
            Ui.Button(_shelfRoot, $"{Ui.Clip((string)d["name"], 30)}\n{d["parts"]} parts · {d["joints"]} joints",
                      new Vector3(0f, 0.1f - i * 0.04f, -0.002f), new Vector2(0.34f, 0.036f),
                      () => StartCoroutine(Load(id)), Ui.BgLight, 0.011f);
        }
    }

    public IEnumerator Load(string id)
    {
        if (!Visible) Open();
        var req = Get($"/api/headset/rover/designs/{UnityWebRequest.EscapeURL(id)}");
        yield return req.SendWebRequest();
        if (_root == null || req.result != UnityWebRequest.Result.Success) yield break;
        PushUndo();
        _designId = id;
        yield return Restore(JObject.Parse(req.downloadHandler.text));
    }

    public IEnumerator ShowBom()
    {
        yield return Save();
        var req = Get($"/api/headset/rover/designs/{_designId}/bom");
        yield return req.SendWebRequest();
        if (_root == null || req.result != UnityWebRequest.Result.Success) yield break;
        var b = JObject.Parse(req.downloadHandler.text);
        ClearShelf();
        ShelfTabs();
        _shelfMode = "BOM";
        _title.text = $"BOM  ·  {_designName}";
        var lines = new List<string>();
        var printed = (JArray)b["print"];
        lines.Add($"PRINT: {printed.Count} parts, {(float)b["petg_g"]:0} g PETG" + ((int)b["needs_split"] > 0 ? $", {b["needs_split"]} too long for the bed (split)" : ""));
        foreach (var g in printed.GroupBy(p => (string)p["part"]).Take(6))
            lines.Add($"  {g.Count()} × {Ui.Clip((string)g.First()["name"], 30)}");
        lines.Add($"BUY:");
        foreach (var x in ((JArray)b["buy"]).Take(5)) lines.Add($"  {x["qty"]} × {Ui.Clip((string)x["name"], 32)}");
        foreach (var h in ((JArray)b["hardware"]).Take(7)) lines.Add($"  {h["qty"]} × {Ui.Clip((string)h["name"], 32)}");
        foreach (var pr in ((JArray)b["problems"]).Take(2)) lines.Add("! " + Ui.Clip((string)pr, 40));
        Ui.Label(_shelfRoot, string.Join("\n", lines), new Vector3(-0.17f, 0.1f, -0.002f), 0.0105f, Ui.Text);
    }

    void UpdateStatus()
    {
        if (_status == null) return;
        var pivots = _joints.Count(j => j.type == "pivot");
        _status.text = $"{_designName}  ·  {_placed.Count} parts  ·  {_joints.Count} joints ({pivots} pivots)" +
                       (_selected != null ? $"  ·  selected: {Ui.Clip(_selected.name, 26)}" : "");
    }

    // --- development -----------------------------------------------------------------------------

    /// Dev command rover_attach:<part>:<hole>:<to id>:<to hole> -- what a snap does, without hands.
    public IEnumerator Attach(string part, int hole, string toId, int toHole)
    {
        var target = _placed.FirstOrDefault(p => p.id == toId);
        if (target == null) yield break;
        yield return AddRoutine(part, null, Quaternion.identity, null);
        var p = _placed.Last();
        var c = p.conns.FirstOrDefault(x => x.id == hole);
        var tc = target.conns.FirstOrDefault(x => x.id == toHole);
        if (c == null || tc == null) yield break;
        BeginHold(p);
        var ta = target.t.TransformPoint(tc.b);
        var end = new End { p = target, c = tc, pos = ta, axis = (target.t.TransformPoint(tc.b) - target.t.TransformPoint(tc.a)).normalized };
        _snapTo = end;
        _snapFrom = c;
        _snapEnd = 0;
        var pose = Align(p, new Pose(p.t.position, p.t.rotation), c, 0, end);
        p.t.SetPositionAndRotation(pose.position, pose.rotation);
        EndHold(p);
    }

    public void PlaceForView()
    {
        if (_root == null) return;
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
        if (_mat != null) return;                     // on a mat it stays on the mat
        _root.SetPositionAndRotation(head.position + head.forward * 0.6f - head.up * 0.25f, Quaternion.LookRotation(flat, Vector3.up));
    }
}
