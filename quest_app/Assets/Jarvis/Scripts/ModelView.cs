// The 3D viewer: a model Jarvis made (design_3d -- OpenSCAD on Jarvis's PC) or any GLB in his model
// library, standing on a small turntable you can grab and set on the desk. Fit shows it about 35 cm
// across; Real size shows a design at its true millimetres (what it'll be when printed). ⟲ ⟳ turn it,
// Spin turns it slowly, ‹ › walk the library. Models come from /api/headset/models (GLB, loaded with
// the Meta SDK's own glTF loader).
using System;
using System.Collections;
using System.Linq;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class ModelView : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;

    public bool Visible => _root != null;

    const float FitSize = 0.35f;
    Transform _root, _turntable, _holder;
    GameObject _model;
    TextMesh _title, _info;
    Pose? _planted;
    JArray _library;
    int _index = -1;
    string _shown;
    bool _realSize, _spin;
    float _zoom = 1f;
    Bounds _bounds;
    JToken _sizeMm;
    string _note = "";

    /// Show a model (the newest when id is null). A shelf -- the other matches of a search of his 3D
    /// files -- becomes what ‹ › walk through; without one they walk his designs and recent views.
    public void Show(string id = null, JArray shelf = null)
    {
        if (!Visible) Build();
        if (shelf != null && shelf.Count > 0)
        {
            _library = shelf;
            _index = 0;
            for (var i = 0; i < shelf.Count; i++)
                if ((string)shelf[i]["id"] == id) _index = i;
            StartCoroutine(LoadModel());
            return;
        }
        StartCoroutine(LoadLibrary(id));
    }

    /// Search his 3D files and show the best match, the rest on the shelf (the dev command models_find:).
    public IEnumerator ShowSearch(string query)
    {
        if (!Visible) Build();
        _title.text = $"Looking for \"{Ui.Clip(query, 24)}\"…";
        var req = UnityWebRequest.Get($"{Http()}/api/headset/models?limit=30&q={UnityWebRequest.EscapeURL(query)}");
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 60;
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        var found = req.result == UnityWebRequest.Result.Success
            ? JObject.Parse(req.downloadHandler.text)["models"] as JArray : null;
        if (found == null || found.Count == 0)
        {
            _title.text = $"Nothing matches \"{Ui.Clip(query, 24)}\"";
            yield break;
        }
        Show((string)found[0]["id"], found);
    }

    void Build()
    {
        EnsureLight();
        _root = new GameObject("ModelView").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.SetPositionAndRotation(head.position + flat * 0.6f + Vector3.down * 0.35f, Quaternion.LookRotation(flat, Vector3.up));   // within reach
        }
        // The turntable: a dark disc to grab, with the controls on a strip in front of it.
        var disc = GameObject.CreatePrimitive(PrimitiveType.Cylinder);
        disc.name = "turntable";
        disc.transform.SetParent(_root, false);
        disc.transform.localScale = new Vector3(0.3f, 0.006f, 0.3f);
        disc.GetComponent<Renderer>().sharedMaterial = Ui.PanelBackMat != null ? Ui.PanelBackMat : Ui.PanelMat;
        Ui.SetColor(disc.GetComponent<Renderer>(), new Color(0.05f, 0.08f, 0.11f, 0.95f));
        disc.layer = Ui.Layer;
        Destroy(disc.GetComponent<Collider>());
        var box = disc.AddComponent<BoxCollider>();
        box.size = new Vector3(1f, 2f, 1f);
        var grab = disc.AddComponent<Grabbable>();
        grab.target = _root;
        grab.OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);
        _turntable = Ui.Node(_root, "spin", new Vector3(0f, 0.006f, 0f));
        _holder = Ui.Node(_turntable, "holder", Vector3.zero);
        var strip = Ui.Node(_root, "controls", new Vector3(0f, 0.03f, -0.2f), Quaternion.Euler(30f, 0f, 0f));
        Ui.Quad(strip, "bg", Vector3.zero, new Vector2(0.54f, 0.11f), Ui.Bg, order: 0);
        _title = Ui.Label(strip, "Loading…", new Vector3(-0.26f, 0.05f, -0.002f), 0.016f, Ui.Text);
        _info = Ui.Label(strip, "", new Vector3(0.26f, 0.05f, -0.002f), 0.012f, Ui.Dim, TextAnchor.UpperRight);
        var x = -0.255f;
        void B(string label, Action a, float bw)
        {
            Ui.Button(strip, label, new Vector3(x + bw * 0.5f, -0.025f, -0.002f), new Vector2(bw, 0.04f), a, Ui.BgLight, 0.016f);
            x += bw + 0.006f;
        }
        B("‹", () => Step(-1), 0.036f);
        B("›", () => Step(1), 0.036f);
        B("Turn ‹", () => _turntable.Rotate(0f, 45f, 0f), 0.065f);
        B("Turn ›", () => _turntable.Rotate(0f, -45f, 0f), 0.065f);
        B("Spin", () => _spin = !_spin, 0.055f);
        B("−", () => Zoom(0.8f), 0.036f);
        B("+", () => Zoom(1.25f), 0.036f);
        B("Real size", ToggleRealSize, 0.09f);
        B("×", Close, 0.036f);
    }

    static void EnsureLight()
    {
        if (FindFirstObjectByType<Light>() != null) return;
        var light = new GameObject("ModelLight").AddComponent<Light>();
        light.type = LightType.Directional;
        light.intensity = 1.1f;
        light.transform.rotation = Quaternion.Euler(50f, -30f, 0f);
        RenderSettings.ambientLight = new Color(0.45f, 0.47f, 0.5f);
    }

    IEnumerator LoadLibrary(string id)
    {
        var req = UnityWebRequest.Get(Http() + "/api/headset/models?limit=60");
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 20;
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _title.text = "Couldn't reach Jarvis for models.";
            yield break;
        }
        _library = JObject.Parse(req.downloadHandler.text)["models"] as JArray ?? new JArray();
        if (_library.Count == 0)
        {
            _title.text = "No 3D models yet -- ask Jarvis to design one.";
            yield break;
        }
        _index = 0;
        var found = false;
        if (id != null)
            for (var i = 0; i < _library.Count; i++)
                if ((string)_library[i]["id"] == id)
                {
                    _index = i;
                    found = true;
                }
        if (id != null && !found) _library.Insert(0, new JObject { ["id"] = id, ["name"] = "Model" });
        yield return LoadModel();
    }

    void Step(int delta)
    {
        if (_library == null || _library.Count == 0) return;
        _index = (_index + delta + _library.Count) % _library.Count;
        StartCoroutine(LoadModel());
    }

    IEnumerator LoadModel()
    {
        var item = _library[_index];
        var id = (string)item["id"];
        _title.text = Ui.Clip((string)item["name"], 34) + "  …";
        _info.text = "";
        var req = UnityWebRequest.Get($"{Http()}/api/headset/models/{UnityWebRequest.EscapeURL(id)}/glb");
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        // A big file from his collection is converted the first time it's seen: up to a minute or so.
        req.timeout = 300;
        var op = req.SendWebRequest();
        var started = Time.time;
        while (!op.isDone)
        {
            if (_root != null && Time.time - started > 4f) _info.text = "first look at a big file -- converting";
            yield return null;
        }
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            var why = "";
            try { why = (string)JObject.Parse(req.downloadHandler.text)["detail"] ?? ""; } catch (Exception) { }
            _title.text = "Couldn't load " + Ui.Clip((string)item["name"], 30);
            _info.text = Ui.Clip(why, 60);
            yield break;
        }
        var sizeHeader = req.GetResponseHeader("X-Model-Size-Mm");
        if (!string.IsNullOrEmpty(sizeHeader))
        {
            var parts = sizeHeader.Split(',');
            if (parts.Length == 3) item["size_mm"] = new JArray(parts.Select(p => (JToken)float.Parse(p, System.Globalization.CultureInfo.InvariantCulture)));
        }
        _note = req.GetResponseHeader("X-Model-Note") ?? "";
        GameObject root = null;
        try
        {
            var loader = new OVRGLTFLoader(req.downloadHandler.data);
            if (Ui.ModelMat != null) loader.SetModelShader(Ui.ModelMat.shader);
            root = loader.LoadGLB(false).root;
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] model load: " + e.Message);
        }
        if (root == null)
        {
            _title.text = "That model wouldn't open.";
            yield break;
        }
        if (_model != null) Destroy(_model);
        _model = root;
        _model.transform.SetParent(_holder, false);
        _model.transform.localPosition = Vector3.zero;
        _model.transform.localRotation = Quaternion.identity;
        _model.transform.localScale = Vector3.one;
        _bounds = MeasureLocal();
        _shown = id;
        _sizeMm = item["size_mm"];
        _title.text = Ui.Clip((string)item["name"], 34);
        Fit();
        Debug.Log("[Jarvis] model shown: " + id);
    }

    Bounds MeasureLocal()
    {
        var renderers = _model.GetComponentsInChildren<Renderer>();
        var b = new Bounds(Vector3.zero, Vector3.zero);
        var first = true;
        foreach (var r in renderers)
        {
            var mf = r.GetComponent<MeshFilter>();
            if (mf == null || mf.sharedMesh == null) continue;
            var mb = mf.sharedMesh.bounds;
            // Corners into the holder's space (the model's own nodes may be scaled or turned).
            for (var i = 0; i < 8; i++)
            {
                var corner = mb.center + Vector3.Scale(mb.extents, new Vector3((i & 1) == 0 ? -1 : 1, (i & 2) == 0 ? -1 : 1, (i & 4) == 0 ? -1 : 1));
                var p = _holder.InverseTransformPoint(r.transform.TransformPoint(corner));
                if (first)
                {
                    b = new Bounds(p, Vector3.zero);
                    first = false;
                }
                else b.Encapsulate(p);
            }
        }
        return b;
    }

    void Fit()
    {
        if (_model == null) return;
        var biggest = Mathf.Max(_bounds.size.x, Mathf.Max(_bounds.size.y, _bounds.size.z), 1e-4f);
        var scale = (_realSize ? 1f : FitSize / biggest) * _zoom;
        _holder.localScale = Vector3.one * scale;
        // Stand it on the turntable, centred.
        _holder.localPosition = new Vector3(-_bounds.center.x * scale, -_bounds.min.y * scale, -_bounds.center.z * scale);
        var mm = _sizeMm is JArray a && a.Count == 3 ? $"{(float)a[0]:0.#} × {(float)a[1]:0.#} × {(float)a[2]:0.#} mm" : "";
        _info.text = (_realSize ? "real size" : $"{scale:0.##}×") + (mm.Length > 0 ? "   " + mm : "")
                     + (_note.Length > 0 ? "\n" + _note : "");
    }

    void Zoom(float factor)
    {
        _zoom = Mathf.Clamp(_zoom * factor, 0.1f, 20f);
        Fit();
    }

    void ToggleRealSize()
    {
        _realSize = !_realSize;
        _zoom = 1f;
        Fit();
    }

    void Update()
    {
        if (_spin && _turntable != null) _turntable.Rotate(0f, 20f * Time.deltaTime, 0f);
    }

    public void Close()
    {
        if (_root == null) return;
        _planted = new Pose(_root.position, _root.rotation);
        Destroy(_root.gameObject);
        _root = null;
        _model = null;
    }

    /// Development: square it up to the headset's view.
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 0.8f - head.up * 0.2f;
        _root.rotation = Quaternion.LookRotation(Vector3.ProjectOnPlane(head.forward, Vector3.up), Vector3.up);
    }
}
