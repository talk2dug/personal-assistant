// Quest Design Studio v0: a Tinkercad-style bench in the headset (vault: 02-Projects/Quest Design Studio).
// The design itself lives in Jarvis (core/studio*.py); this is a live window onto it. Jarvis's voice
// edits arrive by polling /api/headset/studio/state; edits made here are sent as ops and the reply's
// state is shown. Nothing about the geometry is decided in the headset.
//
// Hands: pinch a part (near or by ray) and drag it across the bench (1 mm snaps, height locked; Lift
// buttons raise/lower). Pinch-and-let-go without moving, or a fingertip tap from above, selects it.
// A fingertip tap on empty bench clears the selection. "+Select" adds to the selection (for Group).
//
// Coordinates: every mesh GLB is already in the design frame (mm, Z-up, written as glTF Y-up metres:
// gltf = (X, Z, -Y)/1000) and the Meta loader mirrors X. Under designRoot (turned 180° about Y) a
// design point (X,Y,Z) mm lands at bench-local (X, Z, Y)/1000 m: X right, Y away from him, Z up.
// The ONLY places that know this: DesignRootRotation, DesignToBench, BenchToDesignDelta.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;
using UnityEngine.Rendering;

public class StudioBench : MonoBehaviour
{
    public Transform head;
    public HandInput input;
    public Func<string> Http, Token;
    public Func<Vector3, MatManager.Mat> NearestMat;
    /// The desk (DeskManager): its anchor (centre on the surface, forward = away) and size; null if none.
    public Func<Transform> Desk;
    public bool Visible => _root != null;

    // --- the coordinate contract (see the header) ----------------------------------------------------
    public static readonly Quaternion DesignRootRotation = Quaternion.Euler(0f, 180f, 0f);
    public static Vector3 DesignToBench(Vector3 mm) => new Vector3(mm.x, mm.z, mm.y) * 0.001f;
    public static Vector3 BenchToDesignDelta(Vector3 m) => new Vector3(m.x, m.z, m.y) * 1000f;
    /// A loaded GLB under its holder (a child of designRoot). The loader turns its scene root 180° about Y
    /// (OVRGLTFLoader line ~267) on top of mirroring X; that turn is undone here, and designRoot's own
    /// 180° does the job instead. Verified headless by Editor/StudioMappingCheck.cs.
    public static void AttachModel(Transform model, Transform holder)
    {
        model.SetParent(holder, false);
        model.localPosition = Vector3.zero;
        model.localRotation = Quaternion.identity;
        model.localScale = Vector3.one;
    }

    const float PollSeconds = 0.5f;
    const float TapMove = 0.0005f;           // a grab that moved less than this is a tap (select)

    class Entry
    {
        public string id, role = "solid", url, wantUrl;
        public string[] parts = new string[0];
        public Color color = new Color(0.62f, 0.66f, 0.72f);
        public JArray bbox;
        public Transform holder;             // child of designRoot; what moves when dragged
        public Material mat;
        public BoxCollider box;
        public LineRenderer outline;
        public bool dead;
    }

    Transform _root, _designRoot, _gridRoot, _strip, _dims, _printPanel;
    TextMesh _status, _moveLabel;
    UiButton _multiButton;
    MatManager.Mat _mat;
    string _placeKey;
    Vector2 _benchSize = new Vector2(0.6f, 0.4f);
    readonly Dictionary<string, Entry> _entries = new Dictionary<string, Entry>();
    readonly Dictionary<GameObject, Entry> _byHolder = new Dictionary<GameObject, Entry>();
    readonly HashSet<string> _selected = new HashSet<string>();     // mesh ids
    readonly Dictionary<string, JObject> _parts = new Dictionary<string, JObject>();
    string _designId = "", _designName = "", _error = "", _info = "";
    int _version = -1, _stateSeq, _busy;
    JArray _warnings = new JArray();
    bool _multi;
    Shader _shader;
    JObject _pendingState;

    // The drag in progress.
    Entry _held;
    bool _heldWasSelected;
    Vector3 _heldStart, _dragDelta;
    Quaternion _heldRot;
    readonly List<(Entry e, Vector3 start)> _movers = new List<(Entry, Vector3)>();

    // --- open / close ------------------------------------------------------------------------------

    public void Open()
    {
        if (Visible) return;
        _shader = Resources.Load<Shader>("JarvisStudioPart") ?? Shader.Find("Jarvis/StudioPart");
        if (_shader == null) Debug.LogWarning("[Jarvis] studio: part shader missing, falling back to the model material");
        _root = new GameObject("StudioBench").transform;
        Place();
        _designRoot = Ui.Node(_root, "design", Vector3.zero, DesignRootRotation);
        _designRoot.localScale = Vector3.one;
        BuildUi();
        DrawBench();
        _version = -1;
        StartCoroutine(Poll());
        Debug.Log($"[Jarvis] studio open on {(_mat != null ? "mat " + _mat.name : _placeKey)} at {_root.position:F2}");
    }

    public void Close()
    {
        if (_root == null) return;
        foreach (var e in _entries.Values)
        {
            e.dead = true;
            if (e.mat != null) Destroy(e.mat);
        }
        _entries.Clear();
        _byHolder.Clear();
        _selected.Clear();
        _parts.Clear();
        _held = null;
        _movers.Clear();
        _pendingState = null;
        Destroy(_root.gameObject);
        _root = null;
        Debug.Log("[Jarvis] studio closed");
    }

    /// On the nearest mat (2 m), else on the desk, else in front of him at seated table height.
    void Place()
    {
        _mat = NearestMat?.Invoke(head.position);
        var desk = Desk?.Invoke();
        if (_mat != null)
        {
            _root.SetParent(_mat.anchor, false);
            _placeKey = "jarvis_studio_bench_mat_" + _mat.name;
        }
        else if (desk != null && Vector3.Distance(desk.position, head.position) < 2f)
        {
            _root.SetParent(desk, false);
            _placeKey = "jarvis_studio_bench_desk";
        }
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.SetPositionAndRotation(head.position + flat * 0.5f + Vector3.down * 0.45f, Quaternion.LookRotation(flat, Vector3.up));
            _placeKey = null;
            return;
        }
        _root.localPosition = Vector3.zero;
        _root.localRotation = Quaternion.identity;
        LoadPose(_root, _placeKey);
    }

    static void LoadPose(Transform t, string key)
    {
        if (key == null) return;
        var v = PlayerPrefs.GetString(key, "").Split(',');
        if (v.Length != 7) return;
        var f = new float[7];
        for (var i = 0; i < 7; i++)
            float.TryParse(v[i], NumberStyles.Float, CultureInfo.InvariantCulture, out f[i]);
        t.localPosition = new Vector3(f[0], f[1], f[2]);
        t.localRotation = new Quaternion(f[3], f[4], f[5], f[6]);
    }

    static void SavePose(Transform t, string key)
    {
        if (key == null) return;
        var lp = t.localPosition;
        var lr = t.localRotation;
        PlayerPrefs.SetString(key, string.Join(",", new[] { lp.x, lp.y, lp.z, lr.x, lr.y, lr.z, lr.w }
            .Select(x => x.ToString("R", CultureInfo.InvariantCulture))));
        PlayerPrefs.Save();
    }

    // --- the bench and its controls -------------------------------------------------------------------

    void BuildUi()
    {
        // The bench grip: pinch it to move the whole bench (stays level; turns with the wrist).
        var handleNode = Ui.Node(_root, "bench handle", Vector3.zero, Quaternion.Euler(90f, 0f, 0f));
        var handle = Ui.MakeGrabbable(Ui.Handle(handleNode, Vector3.zero, 0.06f), _root);
        handle.followHand = true;
        handle.scalable = false;
        handle.Constrain = free =>
        {
            var fwd = Vector3.ProjectOnPlane(free.rotation * Vector3.forward, Vector3.up);
            return new Pose(free.position, fwd.sqrMagnitude > 0.01f ? Quaternion.LookRotation(fwd.normalized, Vector3.up) : _root.rotation);
        };
        handle.OnPlanted += _ =>
        {
            if (_root == null) return;
            SavePose(_root, _placeKey);
            Debug.Log($"[Jarvis] studio bench moved to {_root.position:F2}");
        };
        _handleNode = handleNode;

        // Status line at the back edge, tipped up toward him.
        var back = Ui.Node(_root, "status", Vector3.zero, Quaternion.Euler(30f, 0f, 0f));
        _backNode = back;
        _status = Ui.Label(back, "Studio: connecting…", Vector3.zero, 0.013f, Ui.Text, TextAnchor.LowerLeft);

        // The action strip, flat on the front edge: a press is the fingertip meeting the surface.
        _strip = Ui.Node(_root, "actions", Vector3.zero, Quaternion.Euler(90f, 0f, 0f));
        const float bw = 0.068f, bh = 0.036f, gap = 0.006f;
        const int perRow = 8;
        var stripW = perRow * bw + (perRow - 1) * gap + 0.02f;
        Ui.Quad(_strip, "bg", Vector3.zero, new Vector2(stripW, 2 * bh + gap + 0.016f), Ui.Bg, order: 0);
        var stripGrab = Ui.MakeGrabbable(Ui.Handle(_strip, new Vector3(-stripW * 0.5f - 0.03f, 0f, 0f), 0.08f), _strip);
        var stripKey = "jarvis_studio_strip_" + (_placeKey ?? "free");
        stripGrab.OnPlanted += _ =>
        {
            if (_root != null && _strip.parent == _root) SavePose(_strip, stripKey);
        };
        var n = 0;
        UiButton B(string label, Action a)
        {
            var row = n / perRow;
            var col = n % perRow;
            n++;
            var x = -stripW * 0.5f + 0.01f + bw * 0.5f + col * (bw + gap);
            var y = (bh + gap) * 0.5f - row * (bh + gap);
            return Ui.Button(_strip, label, new Vector3(x, y, -0.002f), new Vector2(bw, bh), a, Ui.BgLight, 0.012f);
        }
        B("Box", () => Ops(new JObject { ["op"] = "add", ["kind"] = "box" }));
        B("Cylinder", () => Ops(new JObject { ["op"] = "add", ["kind"] = "cylinder" }));
        B("Hole⇄Solid", ToggleHole);
        B("Group", () => OpOnSelection("group"));
        B("Ungroup", () => OpOnSelection("ungroup"));
        B("Duplicate", () => OpOnSelection("duplicate"));
        B("Rotate 90°", () => OpOnSelection("rotate", o => { o["axis"] = "z"; o["deg"] = 90; }));
        B("Reset view", ResetView);
        B("Delete", () => OpOnSelection("delete"));
        B("Undo", () => StartCoroutine(Call("POST", "/api/headset/studio/undo", new JObject(), ApplyState, "Undo")));
        B("Redo", () => StartCoroutine(Call("POST", "/api/headset/studio/redo", new JObject(), ApplyState, "Redo")));
        B("Lift +5", () => OpOnSelection("move", o => o["by"] = new JArray(0, 0, 5)));
        B("Lift −5", () => OpOnSelection("move", o => o["by"] = new JArray(0, 0, -5)));
        _multiButton = B("+Select", ToggleMulti);
        B("Print", () => StartCoroutine(PrintPlan()));
        B("×", Close);
        _stripKey = stripKey;

        // The move readout, floating over whatever's being dragged.
        _moveLabel = Ui.Label(_root, "", Vector3.zero, 0.016f, Ui.Amber, TextAnchor.LowerCenter, "move readout");
        _moveLabel.gameObject.SetActive(false);

        _dims = Ui.Node(_root, "dimensions", Vector3.zero, Quaternion.Euler(20f, 25f, 0f));
    }

    Transform _handleNode, _backNode;
    string _stripKey;
    readonly List<LineRenderer> _gridLines = new List<LineRenderer>();

    /// Border, 50 mm grid, and everything laid out around the bench's edges (redone if its size changes).
    void DrawBench()
    {
        if (_gridRoot != null) Destroy(_gridRoot.gameObject);
        _gridRoot = Ui.Node(_root, "grid", Vector3.zero);
        var hw = _benchSize.x * 0.5f;
        var hd = _benchSize.y * 0.5f;
        const float y = 0.0015f;
        var border = Ui.Line(_gridRoot, "border", new Color(0.25f, 0.78f, 0.98f, 0.9f), 0.002f, loop: true);
        border.positionCount = 4;
        border.SetPositions(new[] { new Vector3(-hw, y, -hd), new Vector3(hw, y, -hd), new Vector3(hw, y, hd), new Vector3(-hw, y, hd) });
        var faint = new Color(0.6f, 0.85f, 1f, 0.16f);
        for (var x = -Mathf.Floor(hw / 0.05f) * 0.05f; x <= hw + 1e-4f; x += 0.05f)
        {
            if (Mathf.Abs(Mathf.Abs(x) - hw) < 1e-4f) continue;
            var l = Ui.Line(_gridRoot, "gx", Mathf.Abs(x) < 1e-4f ? new Color(0.6f, 0.85f, 1f, 0.35f) : faint, 0.0008f);
            l.positionCount = 2;
            l.SetPositions(new[] { new Vector3(x, y, -hd), new Vector3(x, y, hd) });
        }
        for (var z = -Mathf.Floor(hd / 0.05f) * 0.05f; z <= hd + 1e-4f; z += 0.05f)
        {
            if (Mathf.Abs(Mathf.Abs(z) - hd) < 1e-4f) continue;
            var l = Ui.Line(_gridRoot, "gz", Mathf.Abs(z) < 1e-4f ? new Color(0.6f, 0.85f, 1f, 0.35f) : faint, 0.0008f);
            l.positionCount = 2;
            l.SetPositions(new[] { new Vector3(-hw, y, z), new Vector3(hw, y, z) });
        }
        _handleNode.localPosition = new Vector3(-hw - 0.035f, 0.004f, -hd + 0.03f);
        _backNode.localPosition = new Vector3(-hw, 0.02f, hd + 0.01f);
        _strip.localPosition = new Vector3(0f, 0.003f, -hd - 0.06f);
        _strip.localRotation = Quaternion.Euler(90f, 0f, 0f);
        LoadPose(_strip, _stripKey);
        _dims.localPosition = new Vector3(hw + 0.13f, 0.12f, -0.02f);
        if (_printPanel != null) _printPanel.localPosition = new Vector3(0f, 0.2f, hd);
    }

    // --- talking to Jarvis --------------------------------------------------------------------------

    IEnumerator Call(string method, string path, JObject body, Action<JObject> ok, string what)
    {
        var req = new UnityWebRequest(Http() + path, method) { downloadHandler = new DownloadHandlerBuffer(), timeout = 60 };
        if (body != null)
        {
            req.uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(body.ToString(Formatting.None)));
            req.SetRequestHeader("Content-Type", "application/json");
        }
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        _busy++;
        yield return req.SendWebRequest();
        _busy--;
        if (_root == null)
        {
            req.Dispose();
            yield break;
        }
        JObject j = null;
        try { j = JObject.Parse(req.downloadHandler.text); }
        catch (Exception) { }
        if (req.result != UnityWebRequest.Result.Success)
        {
            var detail = j?["detail"]?.ToString() ?? req.error;
            Debug.LogWarning($"[Jarvis] studio {what} failed: {req.responseCode} {detail}");
            ShowError($"{what}: {Ui.Clip(detail, 90)}");
            req.Dispose();
            if (what == "Move") ResetMeshPositions();
            yield break;
        }
        req.Dispose();
        _error = "";
        try { ok?.Invoke(j ?? new JObject()); }
        catch (Exception e) { Debug.LogException(e); }
        UpdateStatus();
    }

    IEnumerator Poll()
    {
        var root = _root;
        while (_root != null && _root == root)
        {
            if (_busy == 0 && _held == null)
            {
                var seq = _stateSeq;
                var req = UnityWebRequest.Get($"{Http()}/api/headset/studio/state?since={_version}");
                req.SetRequestHeader("Authorization", "Bearer " + Token());
                req.timeout = 15;
                yield return req.SendWebRequest();
                if (_root == null || _root != root)
                {
                    req.Dispose();
                    yield break;
                }
                if (req.result == UnityWebRequest.Result.Success)
                {
                    if (_error.StartsWith("Can't reach")) _error = "";
                    JObject j = null;
                    try { j = JObject.Parse(req.downloadHandler.text); }
                    catch (Exception e) { Debug.LogWarning("[Jarvis] studio state: " + e.Message); }
                    // A POST answered while this poll was out has the newer state: drop this one.
                    if (j != null && seq == _stateSeq && _busy == 0) ApplyState(j);
                    UpdateStatus();
                }
                else
                {
                    string detail = req.error;
                    try { detail = JObject.Parse(req.downloadHandler.text)["detail"]?.ToString() ?? detail; }
                    catch (Exception) { }
                    ShowError($"Can't reach the studio ({req.responseCode}): {Ui.Clip(detail, 60)}");
                    req.Dispose();
                    yield return new WaitForSeconds(2f);
                    continue;
                }
                req.Dispose();
            }
            yield return new WaitForSeconds(PollSeconds);
        }
    }

    /// Send one edit; the reply is the new state. `what` names it in errors ("Move" also snaps
    /// dropped parts back if Jarvis refuses it).
    void Ops(JObject op, string what = null)
    {
        _info = "";
        StartCoroutine(Call("POST", "/api/headset/studio/ops", new JObject { ["ops"] = new JArray(op) }, j =>
        {
            ApplyState(j);
            // A new part (Box, Cylinder, Duplicate) comes selected, ready to drag or size.
            var made = new HashSet<string>();
            foreach (var r in j["results"] as JArray ?? new JArray())
            {
                if (r["added"] is JValue a && a.Type == JTokenType.String) made.Add((string)a);
                if (r["duplicated"] is JArray d) foreach (var x in d) made.Add((string)x);
            }
            if (made.Count > 0 && _held == null)
                SetSelection(_entries.Values.Where(e => e.parts.Any(made.Contains)).Select(e => e.id).ToList());
        }, what ?? Cap((string)op["op"])));
    }

    static string Cap(string s) => string.IsNullOrEmpty(s) ? "" : char.ToUpperInvariant(s[0]) + s.Substring(1);

    void OpOnSelection(string op, Action<JObject> extra = null)
    {
        var ids = SelectedParts();
        if (ids.Length == 0)
        {
            ShowInfo("Select a part first");
            return;
        }
        var o = new JObject { ["op"] = op, ["ids"] = new JArray(ids) };
        extra?.Invoke(o);
        Ops(o);
    }

    void ToggleHole()
    {
        var ids = SelectedParts();
        if (ids.Length == 0)
        {
            ShowInfo("Select a part first");
            return;
        }
        var allHoles = _selected.Select(id => _entries.TryGetValue(id, out var e) ? e : null).Where(e => e != null).All(e => e.role == "hole");
        Ops(new JObject { ["op"] = "hole", ["ids"] = new JArray(ids), ["on"] = !allHoles });
    }

    void ToggleMulti()
    {
        _multi = !_multi;
        _multiButton.SetColor(_multi ? Ui.AccentDim : Ui.BgLight);
        _multiButton.SetLabel(_multi ? "+Select ✓" : "+Select");
    }

    // --- state ---------------------------------------------------------------------------------------

    void ApplyState(JObject s)
    {
        if (s == null || _root == null) return;
        if ((bool?)s["unchanged"] == true) return;
        if (s["meshes"] == null && s["design"] == null) return;           // not a state (e.g. {"ok":true})
        if (_held != null)
        {
            _pendingState = s;                                              // never swap a part out of his hand
            return;
        }
        _stateSeq++;
        var design = s["design"] as JObject;
        if (design != null)
        {
            _designId = (string)design["id"] ?? _designId;
            _designName = (string)design["name"] ?? _designName;
            _version = (int?)design["version"] ?? _version;
        }
        if (s["bench"] is JObject bench)
        {
            var size = new Vector2(((float?)bench["w_mm"] ?? 600f) / 1000f, ((float?)bench["d_mm"] ?? 400f) / 1000f);
            if ((size - _benchSize).sqrMagnitude > 1e-8f)
            {
                _benchSize = size;
                DrawBench();
            }
        }
        _warnings = s["warnings"] as JArray ?? new JArray();
        _parts.Clear();
        foreach (var p in s["parts"] as JArray ?? new JArray())
            if (p is JObject po && po["id"] != null) _parts[(string)po["id"]] = po;

        var seen = new HashSet<string>();
        foreach (var m in s["meshes"] as JArray ?? new JArray())
        {
            var id = (string)m["id"];
            var url = (string)m["url"];
            if (string.IsNullOrEmpty(id) || string.IsNullOrEmpty(url)) continue;
            seen.Add(id);
            if (!_entries.TryGetValue(id, out var e)) _entries[id] = e = new Entry { id = id };
            e.role = (string)m["role"] ?? "solid";
            e.parts = (m["parts"] as JArray)?.Select(x => (string)x).ToArray() ?? new string[0];
            e.bbox = m["bbox"] as JArray;
            if (m["color"] is JArray c && c.Count >= 3)
            {
                var r = (float)c[0];
                var g = (float)c[1];
                var b = (float)c[2];
                if (r > 1f || g > 1f || b > 1f) { r /= 255f; g /= 255f; b /= 255f; }
                e.color = new Color(r, g, b, 1f);
            }
            if (e.holder != null)
            {
                e.holder.localPosition = Vector3.zero;       // a dropped part goes home; its replacement (if any) is coming
                e.holder.localRotation = Quaternion.identity;
                Style(e);
                Interaction(e);
            }
            if (e.url != url && e.wantUrl != url)
            {
                e.wantUrl = url;
                StartCoroutine(LoadMesh(e, url));
            }
        }
        foreach (var id in _entries.Keys.Where(k => !seen.Contains(k)).ToList())
        {
            var e = _entries[id];
            e.dead = true;
            if (e.holder != null)
            {
                _byHolder.Remove(e.holder.gameObject);
                Destroy(e.holder.gameObject);
            }
            if (e.mat != null) Destroy(e.mat);
            _entries.Remove(id);
            _selected.Remove(id);
        }
        // Jarvis's idea of the selection ("make this one taller") wins when the state carries it.
        if (s["selection"] is JArray sel)
        {
            var parts = new HashSet<string>(sel.Select(x => (string)x));
            _selected.Clear();
            foreach (var e in _entries.Values)
                if (e.parts.Any(parts.Contains)) _selected.Add(e.id);
        }
        foreach (var e in _entries.Values) Style(e);
        DrawDims();
        UpdateStatus();
    }

    IEnumerator LoadMesh(Entry e, string url)
    {
        var req = UnityWebRequest.Get(Http() + url);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 60;
        yield return req.SendWebRequest();
        while (_held == e && !e.dead && _root != null) yield return null;   // not out of his hand
        if (_root == null || e.dead || e.wantUrl != url)
        {
            req.Dispose();
            yield break;
        }
        if (req.result != UnityWebRequest.Result.Success)
        {
            Debug.LogWarning($"[Jarvis] studio mesh {e.id} failed: {req.responseCode} {req.error}");
            ShowError($"Mesh {e.id}: {req.responseCode} {req.error}");
            e.wantUrl = null;
            req.Dispose();
            yield break;
        }
        GameObject model = null;
        try
        {
            var loader = new OVRGLTFLoader(req.downloadHandler.data);
            if (Ui.ModelMat != null) loader.SetModelShader(Ui.ModelMat.shader);
            model = loader.LoadGLB(false).root;
        }
        catch (Exception ex)
        {
            Debug.LogWarning($"[Jarvis] studio mesh {e.id} wouldn't load: {ex.Message}");
        }
        req.Dispose();
        if (model == null)
        {
            ShowError($"Mesh {e.id} wouldn't open");
            e.wantUrl = null;
            yield break;
        }
        var holder = new GameObject("studio " + e.id).transform;
        holder.SetParent(_designRoot, false);
        AttachModel(model.transform, holder);
        if (e.mat == null)
        {
            e.mat = _shader != null ? new Material(_shader) : Ui.ModelMat != null ? new Material(Ui.ModelMat) : null;
            if (e.mat != null) e.mat.name = "studio " + e.id;
        }
        foreach (var r in e.mat == null ? new Renderer[0] : model.GetComponentsInChildren<Renderer>(true))
        {
            foreach (var old in r.sharedMaterials)
                if (old != null) Destroy(old);
            var mats = new Material[Mathf.Max(1, r.sharedMaterials.Length)];
            for (var i = 0; i < mats.Length; i++) mats[i] = e.mat;
            r.sharedMaterials = mats;
            r.shadowCastingMode = ShadowCastingMode.Off;
            r.receiveShadows = false;
        }
        // Swap: the old mesh stayed up until now (no flicker).
        if (e.holder != null)
        {
            _byHolder.Remove(e.holder.gameObject);
            Destroy(e.holder.gameObject);
        }
        e.holder = holder;
        e.url = url;
        e.box = null;
        e.outline = null;
        _byHolder[holder.gameObject] = e;
        var lb = LocalBounds(holder);
        holder.gameObject.layer = Ui.Layer;
        e.box = holder.gameObject.AddComponent<BoxCollider>();
        e.box.center = lb.center;
        e.box.size = Vector3.Max(lb.size, Vector3.one * 0.004f);
        e.outline = Outline(holder, lb);
        Interaction(e);
        Style(e);
        CheckMapping(e);
    }

    /// Log where the mesh actually landed against where its server bbox says it should be: the proof
    /// (or not) of the coordinate contract.
    void CheckMapping(Entry e)
    {
        if (e.bbox == null || e.bbox.Count != 2) return;
        try
        {
            var a = new Vector3((float)e.bbox[0][0], (float)e.bbox[0][1], (float)e.bbox[0][2]);
            var b = new Vector3((float)e.bbox[1][0], (float)e.bbox[1][1], (float)e.bbox[1][2]);
            var want = new Bounds(DesignToBench(a), Vector3.zero);
            want.Encapsulate(DesignToBench(b));
            var got = BenchBounds(e.holder);
            var err = Mathf.Max((want.min - got.min).magnitude, (want.max - got.max).magnitude) * 1000f;
            Debug.Log($"[Jarvis] studio mapping {e.id}: design bbox {a:F1}..{b:F1} mm -> want bench {want.min * 1000f:F1}..{want.max * 1000f:F1} mm, " +
                      $"got {got.min * 1000f:F1}..{got.max * 1000f:F1} mm, error {err:F2} mm {(err < 1f ? "OK" : "MISMATCH")}");
        }
        catch (Exception ex)
        {
            Debug.LogWarning("[Jarvis] studio mapping check: " + ex.Message);
        }
    }

    Bounds BenchBounds(Transform t)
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
                var p = _root.InverseTransformPoint(mf.transform.TransformPoint(corner));
                if (first) { b = new Bounds(p, Vector3.zero); first = false; }
                else b.Encapsulate(p);
            }
        }
        return b;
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

    /// The selection box: the 12 edges of the bounds, in one line (some edges walked twice).
    static LineRenderer Outline(Transform holder, Bounds b)
    {
        var l = Ui.Line(holder, "selection box", Ui.Accent, 0.0015f);
        Vector3 C(int x, int y, int z) => new Vector3(x == 0 ? b.min.x : b.max.x, y == 0 ? b.min.y : b.max.y, z == 0 ? b.min.z : b.max.z);
        var pts = new[]
        {
            C(0,0,0), C(1,0,0), C(1,0,1), C(0,0,1), C(0,0,0), C(0,1,0), C(1,1,0), C(1,0,0), C(1,1,0),
            C(1,1,1), C(1,0,1), C(1,1,1), C(0,1,1), C(0,0,1), C(0,1,1), C(0,1,0),
        };
        l.positionCount = pts.Length;
        l.SetPositions(pts);
        l.enabled = false;
        return l;
    }

    void Style(Entry e)
    {
        if (e.mat == null) return;
        var sel = _selected.Contains(e.id);
        Color c;
        var see = false;
        var stripes = 0f;
        switch (e.role)
        {
            case "hole":
                c = new Color(1f, 0.28f, 0.24f, 0.4f);
                see = true;
                stripes = 1f;
                break;
            case "ghost":
                c = new Color(0.35f, 0.85f, 1f, 0.3f);
                see = true;
                break;
            default:
                c = e.color;
                c.a = 1f;
                break;
        }
        if (_shader == null)
        {
            if (e.mat.HasProperty("_BaseColor")) e.mat.SetColor("_BaseColor", sel ? Color.Lerp(c, Ui.Accent, 0.35f) : c);
            e.mat.color = sel ? Color.Lerp(c, Ui.Accent, 0.35f) : c;
        }
        else
        {
            e.mat.SetColor("_Color", c);
            e.mat.SetColor("_Emit", sel ? new Color(0.1f, 0.3f, 0.42f, 0f) : Color.black);
            e.mat.SetFloat("_Stripes", stripes);
            e.mat.SetFloat("_SrcBlend", see ? (float)BlendMode.SrcAlpha : (float)BlendMode.One);
            e.mat.SetFloat("_DstBlend", see ? (float)BlendMode.OneMinusSrcAlpha : (float)BlendMode.Zero);
            e.mat.SetFloat("_ZWrite", see ? 0f : 1f);
            e.mat.renderQueue = see ? 3000 : 2000;
        }
        if (e.outline != null) e.outline.enabled = sel;
    }

    /// Solids and holes: grab to move, pinch-tap to select. Ghosts: select only (never moved by hand).
    void Interaction(Entry e)
    {
        if (e.holder == null) return;
        var go = e.holder.gameObject;
        var grab = go.GetComponent<Grabbable>();
        var button = go.GetComponent<UiButton>();
        if (e.role == "ghost")
        {
            if (grab != null) Destroy(grab);
            if (button == null)
            {
                button = go.AddComponent<UiButton>();
                button.Init(null, null, Color.clear, () => Tap(e));
                button.Silent = true;
            }
            return;
        }
        if (button != null) Destroy(button);
        if (grab != null) return;
        grab = go.AddComponent<Grabbable>();
        grab.target = e.holder;
        grab.followHand = true;
        grab.scalable = false;
        grab.Constrain = free => DragTo(free);
        grab.OnGrabbed += _ => BeginDrag(e);
        grab.OnPlanted += _ => EndDrag(e);
    }

    // --- selecting -------------------------------------------------------------------------------------

    string[] SelectedParts() =>
        _selected.Where(_entries.ContainsKey).SelectMany(id => _entries[id].parts).Distinct().ToArray();

    void Tap(Entry e)
    {
        if (_multi)
        {
            if (!_selected.Remove(e.id)) _selected.Add(e.id);
        }
        else if (_selected.Count == 1 && _selected.Contains(e.id)) _selected.Clear();
        else
        {
            _selected.Clear();
            _selected.Add(e.id);
        }
        SelectionChanged();
    }

    void SetSelection(IEnumerable<string> meshIds)
    {
        _selected.Clear();
        foreach (var id in meshIds) _selected.Add(id);
        SelectionChanged();
    }

    void SelectionChanged()
    {
        foreach (var e in _entries.Values) Style(e);
        DrawDims();
        UpdateStatus();
        StartCoroutine(Call("POST", "/api/headset/studio/select", new JObject { ["ids"] = new JArray(SelectedParts()) }, null, "Select"));
    }

    // --- dragging -----------------------------------------------------------------------------------

    void BeginDrag(Entry e)
    {
        _held = e;
        _heldWasSelected = _selected.Contains(e.id);
        if (!_heldWasSelected)
        {
            if (!_multi) _selected.Clear();
            _selected.Add(e.id);
            SelectionChanged();
        }
        _heldStart = _root.InverseTransformPoint(e.holder.position);
        _heldRot = e.holder.rotation;
        _dragDelta = Vector3.zero;
        // Everything selected moves together (a box and the holes cut in it).
        _movers.Clear();
        foreach (var id in _selected)
            if (id != e.id && _entries.TryGetValue(id, out var o) && o.holder != null && o.role != "ghost")
                _movers.Add((o, _root.InverseTransformPoint(o.holder.position)));
        _moveLabel.gameObject.SetActive(true);
        _moveLabel.text = "x 0 · y 0 mm";
    }

    /// Where a dragged part goes: across the bench plane only, height locked, 1 mm steps.
    Pose DragTo(Pose free)
    {
        if (_held == null || _held.holder == null || _root == null) return free;
        var raw = _root.InverseTransformPoint(free.position) - _heldStart;
        raw.y = 0f;
        // Snap in the design's own millimetres, whatever the view's zoom and turn.
        var dd = ViewToDesign(raw);
        dd.x = Mathf.Round(dd.x * 1000f) / 1000f;
        dd.z = Mathf.Round(dd.z * 1000f) / 1000f;
        _dragDelta = dd;
        var d = DesignToView(dd);
        foreach (var (o, start) in _movers)
            if (o.holder != null) o.holder.position = _root.TransformPoint(start + d);
        var mm = BenchToDesignDelta(dd);
        _moveLabel.text = $"x {mm.x:0} · y {mm.y:0} mm";
        return new Pose(_root.TransformPoint(_heldStart + d), _heldRot);
    }

    void EndDrag(Entry e)
    {
        _moveLabel.gameObject.SetActive(false);
        var d = _dragDelta;
        var moved = _movers.Select(m => m.e).Prepend(e).ToList();
        _held = null;
        if (DesignToView(d).magnitude < TapMove)
        {
            // A pinch that didn't move: a tap.
            ResetMeshPositions();
            _movers.Clear();
            if (_heldWasSelected) Tap(e);
            FlushPending();
            return;
        }
        var mm = BenchToDesignDelta(d);
        var ids = moved.SelectMany(x => x.parts).Distinct().ToArray();
        Debug.Log($"[Jarvis] studio move {string.Join(",", ids)} by {mm.x:0.0},{mm.y:0.0},{mm.z:0.0} mm");
        Ops(new JObject
        {
            ["op"] = "move", ["ids"] = new JArray(ids),
            ["by"] = new JArray(Math.Round(mm.x, 1), Math.Round(mm.y, 1), Math.Round(mm.z, 1)),
        }, "Move");
        _movers.Clear();
        _pendingState = null;      // the move's reply is newer
    }

    void FlushPending()
    {
        if (_pendingState == null) return;
        var s = _pendingState;
        _pendingState = null;
        ApplyState(s);
    }

    void ResetMeshPositions()
    {
        foreach (var e in _entries.Values)
            if (e.holder != null && e != _held)
            {
                e.holder.localPosition = Vector3.zero;
                e.holder.localRotation = Quaternion.identity;
            }
    }

    // --- dimensions -----------------------------------------------------------------------------------

    void DrawDims()
    {
        if (_dims == null) return;
        for (var i = _dims.childCount - 1; i >= 0; i--) Destroy(_dims.GetChild(i).gameObject);
        var parts = SelectedParts();
        if (parts.Length != 1 || !_parts.TryGetValue(parts[0], out var p)) return;
        var id = parts[0];
        var size = p["size"] as JArray;
        Ui.Quad(_dims, "bg", Vector3.zero, new Vector2(0.24f, 0.17f), Ui.Bg, order: 0);
        Ui.Label(_dims, $"{Ui.Clip((string)p["name"] ?? id, 22)}", new Vector3(-0.11f, 0.075f, 0f), 0.014f, Ui.Text);
        Ui.Label(_dims, $"{p["kind"]} · {p["role"]}" + (p["group"] != null && p["group"].Type != JTokenType.Null ? $" · {p["group"]}" : ""),
                 new Vector3(-0.11f, 0.052f, 0f), 0.011f, Ui.Dim);
        string[] names = { "W", "D", "H" };
        string[] axes = { "x", "y", "z" };
        for (var a = 0; a < 3; a++)
        {
            var y = 0.018f - a * 0.042f;
            var v = size != null && size.Count > a ? (float)size[a] : 0f;
            var axis = axes[a];
            Ui.Label(_dims, $"{names[a]} {v:0.#}", new Vector3(-0.112f, y, 0f), 0.013f, Ui.Text, TextAnchor.MiddleLeft);
            var x = -0.03f;
            foreach (var step in new[] { -10, -1, 1, 10 })
            {
                var by = step;
                Ui.Button(_dims, (step > 0 ? "+" : "−") + Math.Abs(step), new Vector3(x + 0.016f, y, -0.002f), new Vector2(0.032f, 0.032f),
                          () => Ops(new JObject { ["op"] = "resize", ["id"] = id, ["axis"] = axis, ["by"] = by }), Ui.BgLight, 0.011f);
                x += 0.036f;
            }
        }
    }

    // --- printing ---------------------------------------------------------------------------------------

    // How the parts print (print_farm settings, 2026-10-26 -- "allow me to choose how I want the parts
    // printed ... we currently have bed adhesive issues"). Tap a choice to step through its options; the
    // plan is asked for again with it. Blank = his saved default for the filament.
    static readonly (string key, string label, string[] values, string[] shown)[] PrintChoices =
    {
        ("quality", "Quality", new[] { "standard", "fine", "draft" }, new[] { "Standard", "Fine", "Draft" }),
        ("orient", "Which way up", new[] { "auto", "as_is" }, new[] { "Best face", "As designed" }),
        ("adhesion", "Bed adhesion", new[] { "", "auto", "brim", "raft", "skirt" }, new[] { "My default", "Auto", "Brim", "Raft", "Skirt" }),
        ("supports", "Supports", new[] { "", "auto", "off", "plate", "everywhere" }, new[] { "My default", "Auto", "Off", "From bed", "Everywhere" }),
    };
    readonly Dictionary<string, int> _printChoice = new Dictionary<string, int>();

    JObject PrintBody()
    {
        var settings = new JObject();
        var body = new JObject { ["settings"] = settings };
        foreach (var (key, _, values, _) in PrintChoices)
        {
            var v = values[_printChoice.TryGetValue(key, out var i) ? i : 0];
            if (v == "") continue;
            if (key == "quality") body["quality"] = v;
            else settings[key] = v;
        }
        return body;
    }

    IEnumerator PrintPlan()
    {
        ClosePrintPanel();
        ShowInfo("Planning the print…");
        JObject plan = null;
        yield return Call("POST", "/api/headset/studio/print", PrintBody(), j => plan = j, "Print");
        if (plan == null || _root == null) yield break;
        var token = (string)plan["token"];
        _info = "";
        _printPanel = Ui.Node(_root, "print", new Vector3(0f, 0.22f, _benchSize.y * 0.5f), Quaternion.Euler(15f, 0f, 0f));
        Ui.Quad(_printPanel, "bg", Vector3.zero, new Vector2(0.42f, 0.34f), Ui.Bg, order: 0);
        Ui.Label(_printPanel, "Print plan", new Vector3(-0.2f, 0.16f, 0f), 0.016f, Ui.Accent);
        Ui.Label(_printPanel, Ui.Wrap((string)plan["plan"] ?? "", 54, 9), new Vector3(-0.2f, 0.135f, 0f), 0.0102f, Ui.Text);
        for (var c = 0; c < PrintChoices.Length; c++)
        {
            var (key, label, values, shown) = PrintChoices[c];
            var at = _printChoice.TryGetValue(key, out var i) ? i : 0;
            var x = -0.155f + (c % 2) * 0.21f;
            var y = -0.045f - (c / 2) * 0.045f;
            var k = key;
            var n = values.Length;
            Ui.Button(_printPanel, $"{label}: {shown[at]}", new Vector3(x + 0.05f, y, -0.002f), new Vector2(0.2f, 0.038f), () =>
            {
                _printChoice[k] = ((_printChoice.TryGetValue(k, out var j) ? j : 0) + 1) % n;
                StartCoroutine(PrintPlan());
            }, Ui.BgLight, 0.0105f);
        }
        if (!string.IsNullOrEmpty(token))
            Ui.Button(_printPanel, "Confirm", new Vector3(-0.07f, -0.145f, -0.002f), new Vector2(0.12f, 0.036f),
                      () => StartCoroutine(ConfirmPrint(token)), Ui.AccentDim, 0.014f);
        Ui.Button(_printPanel, "Cancel", new Vector3(0.07f, -0.145f, -0.002f), new Vector2(0.12f, 0.036f), ClosePrintPanel, Ui.BgLight, 0.014f);
        UpdateStatus();
    }

    IEnumerator ConfirmPrint(string token)
    {
        ClosePrintPanel();
        ShowInfo("Sending to the printers…");
        yield return Call("POST", "/api/headset/studio/print", new JObject { ["confirm"] = token },
                          j => ShowInfo((string)j["message"] ?? "Sent."), "Print");
    }

    void ClosePrintPanel()
    {
        if (_printPanel != null) Destroy(_printPanel.gameObject);
        _printPanel = null;
    }

    // --- status -------------------------------------------------------------------------------------

    void ShowError(string s)
    {
        _error = s;
        UpdateStatus();
    }

    void ShowInfo(string s)
    {
        _info = s;
        UpdateStatus();
    }

    void UpdateStatus()
    {
        if (_status == null) return;
        var sb = new StringBuilder();
        sb.Append(string.IsNullOrEmpty(_designName) ? "Studio" : Ui.Clip(_designName, 40));
        if (_version >= 0) sb.Append($"  ·  v{_version}");
        sb.Append($"  ·  {_entries.Count} meshes");
        var sel = SelectedParts();
        if (sel.Length > 0) sb.Append($"  ·  {sel.Length} selected");
        if (_multi) sb.Append("  ·  +select");
        foreach (var w in _warnings.Take(3)) sb.Append("\n<color=#ffb347>! " + Ui.Clip((string)w, 80) + "</color>");
        if (!string.IsNullOrEmpty(_info)) sb.Append("\n" + Ui.Clip(_info, 90));
        if (!string.IsNullOrEmpty(_error)) sb.Append("\n<color=#ff6b60>" + _error + "</color>");
        _status.text = sb.ToString();
    }

    // --- fingertips: tap a part from above to select it; tap empty bench to clear ----------------------

    readonly Entry[] _pokeEntry = new Entry[2];
    readonly float[] _pokeStart = new float[2];
    readonly bool[] _pokeSpoiled = new bool[2];
    readonly bool[] _benchArmed = new bool[2];
    readonly Vector3?[] _prevTip = new Vector3?[2];
    float _benchTapCooldown;

    void Update()
    {
        if (_root == null) return;
        if (_held != null && _held.holder != null && head != null)
        {
            var top = _held.box != null ? _held.holder.TransformPoint(_held.box.center + Vector3.up * _held.box.size.y * 0.5f) : _held.holder.position;
            _moveLabel.transform.position = top + Vector3.up * 0.03f;
            _moveLabel.transform.rotation = Quaternion.LookRotation(_moveLabel.transform.position - head.position, Vector3.up);
        }
        if (input == null) return;
        TwoHandView();
        Fingertip(0, input.leftHand, input.leftSkeleton);
        Fingertip(1, input.rightHand, input.rightSkeleton);
        _benchTapCooldown -= Time.deltaTime;
    }

    void Fingertip(int i, OVRHand hand, OVRSkeleton skeleton)
    {
        if (hand == null || !hand.IsTracked || !hand.IsDataHighConfidence || !HandInput.Tip(skeleton, false, out var tip))
        {
            _pokeEntry[i] = null;
            _prevTip[i] = null;
            _benchArmed[i] = false;
            return;
        }
        var pinching = hand.GetFingerIsPinching(OVRHand.HandFinger.Index);
        Entry inside = null;
        foreach (var c in Physics.OverlapSphere(tip, 0.006f, 1 << Ui.Layer, QueryTriggerInteraction.Collide))
            if (_byHolder.TryGetValue(c.gameObject, out var e) && !e.dead)
            {
                inside = e;
                break;
            }
        // A part: a tap is coming down onto it from above, and coming away again soon, without a grab.
        if (_pokeEntry[i] != null)
        {
            if (_held != null || pinching) _pokeSpoiled[i] = true;
            if (inside != _pokeEntry[i])
            {
                var e = _pokeEntry[i];
                _pokeEntry[i] = null;
                if (!_pokeSpoiled[i] && Time.time - _pokeStart[i] < 0.8f && _held == null && !e.dead) Tap(e);
            }
        }
        else if (inside != null && _prevTip[i].HasValue && _held == null && !pinching && inside.box != null)
        {
            var prev = inside.holder.InverseTransformPoint(_prevTip[i].Value);
            var topY = inside.box.center.y + inside.box.size.y * 0.5f;
            if (prev.y > topY - 0.002f)
            {
                _pokeEntry[i] = inside;
                _pokeStart[i] = Time.time;
                _pokeSpoiled[i] = false;
            }
        }
        // Empty bench: the fingertip comes down onto the surface inside the border.
        var local = _root.InverseTransformPoint(tip);
        var onBench = Mathf.Abs(local.x) < _benchSize.x * 0.5f && Mathf.Abs(local.z) < _benchSize.y * 0.5f;
        if (!onBench || local.y > 0.03f) _benchArmed[i] = onBench && local.y > 0.03f;
        else if (_benchArmed[i] && local.y < 0.01f && inside == null && !pinching && _held == null)
        {
            _benchArmed[i] = false;
            if (_benchTapCooldown <= 0f && _selected.Count > 0)
            {
                _benchTapCooldown = 0.5f;
                Debug.Log("[Jarvis] studio: tapped empty bench, selection cleared");
                SetSelection(new string[0]);
            }
        }
        _prevTip[i] = tip;
    }

    // --- the view: both hands pinch over the bench, spread to zoom, twist to turn, move to pan ----------
    //
    // Jack, 2026-10-26: "both hands pinching and spreading zooms ... like how you see Tony Stark working
    // with his AR". The design (not the bench or its grid) scales and turns about the point between his
    // hands, so whatever he pinched around stays under his fingers. It's only the view: the design's
    // millimetres don't change, and drags convert through ViewToDesign.

    float _zoom = 1f, _yaw;
    bool _zooming;
    Vector3 _z0Mid, _z0Vec, _z0Pos;
    float _z0Zoom, _z0Yaw;
    TextMesh _zoomLabel;

    Quaternion YawRot => Quaternion.Euler(0f, _yaw, 0f);
    Vector3 ViewToDesign(Vector3 rootDelta) => Quaternion.Inverse(YawRot) * rootDelta / _zoom;
    Vector3 DesignToView(Vector3 designDelta) => YawRot * designDelta * _zoom;

    bool OverBench(Vector3 world)
    {
        var l = _root.InverseTransformPoint(world);
        return Mathf.Abs(l.x) < _benchSize.x * 0.5f + 0.2f && Mathf.Abs(l.z) < _benchSize.y * 0.5f + 0.2f && l.y > -0.1f && l.y < 0.6f;
    }

    void TwoHandView()
    {
        var both = input.IsPinching(0) && input.IsPinching(1);
        var a = input.PinchPosition(0);
        var b = input.PinchPosition(1);
        if (!_zooming)
        {
            if (!both || input.Holding || _held != null || !OverBench(a) || !OverBench(b)) return;
            _zooming = true;
            input.SuppressGrab = true;
            var la = _root.InverseTransformPoint(a);
            var lb = _root.InverseTransformPoint(b);
            _z0Mid = new Vector3((la.x + lb.x) * 0.5f, 0f, (la.z + lb.z) * 0.5f);
            _z0Vec = new Vector3(lb.x - la.x, 0f, lb.z - la.z);
            _z0Pos = _designRoot.localPosition;
            _z0Zoom = _zoom;
            _z0Yaw = _yaw;
            if (_zoomLabel == null)
                _zoomLabel = Ui.Label(_root, "", Vector3.zero, 0.02f, Ui.Accent, TextAnchor.LowerCenter, "zoom readout");
            _zoomLabel.gameObject.SetActive(true);
            Debug.Log("[Jarvis] studio: two-hand view started");
            return;
        }
        if (!both)
        {
            _zooming = false;
            input.SuppressGrab = false;
            if (_zoomLabel != null) _zoomLabel.gameObject.SetActive(false);
            Debug.Log($"[Jarvis] studio: view {_zoom:0.00}x, turned {_yaw:0} deg");
            return;
        }
        var na = _root.InverseTransformPoint(a);
        var nb = _root.InverseTransformPoint(b);
        var mid = new Vector3((na.x + nb.x) * 0.5f, 0f, (na.z + nb.z) * 0.5f);
        var vec = new Vector3(nb.x - na.x, 0f, nb.z - na.z);
        if (_z0Vec.magnitude < 0.02f || vec.magnitude < 0.02f) return;
        var zoom = Mathf.Clamp(_z0Zoom * vec.magnitude / _z0Vec.magnitude, 0.25f, 8f);
        var turn = Vector3.SignedAngle(_z0Vec, vec, Vector3.up);
        _zoom = zoom;
        _yaw = _z0Yaw + turn;
        // Keep the design point that was between his hands between them.
        var pos = mid + Quaternion.Euler(0f, turn, 0f) * (_z0Pos - _z0Mid) * (zoom / _z0Zoom);
        ApplyView(pos);
        _zoomLabel.transform.position = _root.TransformPoint(mid + Vector3.up * 0.12f);
        _zoomLabel.transform.rotation = Quaternion.LookRotation(_zoomLabel.transform.position - head.position, Vector3.up);
        _zoomLabel.text = $"{_zoom:0.0}×  {Mathf.Repeat(_yaw + 180f, 360f) - 180f:0}°";
    }

    void ApplyView(Vector3 localPos)
    {
        _designRoot.localPosition = new Vector3(localPos.x, 0f, localPos.z);
        _designRoot.localRotation = YawRot * DesignRootRotation;
        _designRoot.localScale = Vector3.one * _zoom;
    }

    void ResetView()
    {
        _zoom = 1f;
        _yaw = 0f;
        ApplyView(Vector3.zero);
        ShowInfo("View reset: real size");
    }

    /// Development (--ez testview true): square the bench up in front of the headset's view.
    public void PlaceForView()
    {
        if (_root == null || _mat != null) return;
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up);
        if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
        _root.SetParent(null, true);
        _root.SetPositionAndRotation(head.position + head.forward * 0.6f - head.up * 0.3f, Quaternion.LookRotation(flat.normalized, Vector3.up));
    }
}
