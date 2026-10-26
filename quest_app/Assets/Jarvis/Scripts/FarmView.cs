// The print farm in the room (Jack, 2026-10-25: "a visual representation of my 3d printer farm in the
// oculus"). One little Kobra 3 per printer, home ones then office ones: the part on its bed grows
// with the print's progress, the gantry rides on top of it, the toolhead moves while it prints, and
// the strip on the front glows by state. A card above each says what it's doing (progress, layer,
// time left, temperatures, the job, filament, bed clear) with its camera when it has one -- tap the
// picture for the live stream. "Show the printers" / "hide the printers", or wrist Printers.
// Data: /api/printers (routes/printers.py) every 5 s, the queue every 15 s.
//
// Fully interactive (Jack, same night: "Yes fully interactive"): each card has its controls --
// pause / resume, cancel (asks on the card first), "bed is clear" (his own press is the only way a
// bed is ever marked clear), and the loaded filament. The Queue panel lists jobs and drops queued
// ones. Starting a specific file stays in chat, where Jarvis names it and asks.
//
// It lives with the real printers (2026-10-26, RoomScale.cs): move the farm next to them once and that
// spot is pinned on the headset. From then on it appears by itself when he walks within ~2 m of the
// printers and tucks away when he walks off (more than ~4.5 m). Closing it while standing there keeps
// it closed until he's walked away and come back.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class FarmView : MonoBehaviour
{
    public Transform head;
    public RoomScale room;
    public Func<string> Http, Token;
    /// Open a Jarvis camera live (MjpegView): key, title.
    public Action<string, string> OpenCamera;

    public bool Visible => _root != null;

    const float Spacing = 0.3f, GroupGap = 0.12f;
    const float CardW = 0.26f, CardH = 0.25f, CardY = 0.39f;
    const float PartMax = 0.07f;                          // a finished print's height on the model

    class Station
    {
        public string name;
        public Transform root, gantry, toolhead, part;
        public Renderer strip;
        public TextMesh title, state, line1, line2, line3, line4;
        public Transform bar;
        public Renderer barFill, shot;
        public Material partMat, stripMat;
        public Texture2D tex;
        public bool printing, camera, fetching;
        public float shotAt;
        public float phase;
        public UiButton a, b;
        public Action aAct, bAct;
        public float confirmUntil, noteUntil;
        public bool busy;
        public string note;
        public JToken last;
    }

    Transform _root, _stations;
    TextMesh _label;
    Pose? _planted;
    readonly List<Station> _list = new List<Station>();
    string _layout = "";
    float _nextFleet, _nextQueue;
    int _queued;
    bool _loading;
    Shader _shader;
    readonly List<string> _materials = new List<string>();
    Transform _queuePanel;
    JArray _jobs = new JArray();

    public void Show()
    {
        if (!Visible) Build();
        _nextFleet = 0f;
        _nextQueue = 0f;
    }

    public void Hide()
    {
        if (_root == null) return;
        if (Near(ShowWithin)) _snoozed = true;     // he closed it standing at the printers: leave it closed
        _autoShown = false;
        _planted = new Pose(_root.position, _root.rotation);
        foreach (var s in _list)
        {
            if (s.tex != null) Destroy(s.tex);
            Destroy(s.partMat);
            Destroy(s.stripMat);
        }
        _list.Clear();
        _layout = "";
        _queuePanel = null;
        Destroy(_root.gameObject);
        _root = null;
    }

    public void Toggle()
    {
        if (Visible) Hide();
        else Show();
    }

    void Build()
    {
        _shader ??= Resources.Load<Shader>("JarvisStudioPart") ?? Shader.Find("Jarvis/StudioPart");
        _root = new GameObject("PrintFarm").transform;
        if (room != null && room.TryGet(PinName, out var pin)) _root.SetPositionAndRotation(pin.position, pin.rotation);
        else if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            // Low and a little way off, like a shelf of printers across the desk.
            _root.SetPositionAndRotation(head.position + flat * 1.2f + Vector3.down * 0.45f, Quaternion.LookRotation(flat, Vector3.up));
        }
        var bar = Ui.Node(_root, "header", new Vector3(0f, CardY + CardH * 0.5f + 0.1f, 0f));
        var bg = Ui.Quad(bar, "bg", Vector3.zero, new Vector2(0.9f, 0.06f), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bg, _root).OnPlanted += _ =>
        {
            _planted = new Pose(_root.position, _root.rotation);
            if (room == null) return;
            room.Pin(PinName, _planted.Value);
            _pinnedNote = Time.unscaledTime + 4f;
            _label.text = "Print farm · pinned here: it'll be waiting when you walk over";
        };
        Ui.Quad(bar, "edge", new Vector3(0f, 0.028f, -0.0005f), new Vector2(0.9f, 0.004f), Ui.Accent);
        _label = Ui.Label(bar, "Print farm · asking the printers…", new Vector3(-0.43f, 0.012f, -0.003f), 0.022f, Ui.Text);
        Ui.Button(bar, "Queue", new Vector3(0.33f, 0f, -0.003f), new Vector2(0.1f, 0.04f), ToggleQueue, Ui.BgLight, 0.018f);
        Ui.Button(bar, "×", new Vector3(0.42f, 0f, -0.003f), new Vector2(0.045f, 0.04f), Hide, Ui.BgLight, 0.026f);
        _stations = Ui.Node(_root, "stations", Vector3.zero);
    }

    const string PinName = "printers";
    const float ShowWithin = 2.2f, HideBeyond = 4.5f;
    bool _autoShown, _snoozed;
    float _nextNear, _pinnedNote;

    /// He's within `metres` of the printers' pin (on the floor plan -- height doesn't count).
    bool Near(float metres)
    {
        if (room == null || head == null || !room.TryGet(PinName, out var pin)) return false;
        return Vector3.ProjectOnPlane(pin.position - head.position, Vector3.up).magnitude < metres;
    }

    void Proximity()
    {
        if (room == null || !room.Has(PinName) || Time.unscaledTime < _nextNear) return;
        _nextNear = Time.unscaledTime + 0.5f;
        var near = Near(ShowWithin);
        var far = !Near(HideBeyond);
        if (far) _snoozed = false;
        if (!Visible && near && !_snoozed)
        {
            Debug.Log("[Jarvis] walked up to the printers: farm shown");
            Show();
            _autoShown = true;
        }
        else if (Visible && _autoShown && far)
        {
            Debug.Log("[Jarvis] walked away from the printers: farm tucked away");
            Hide();
        }
    }

    void Update()
    {
        Proximity();
        if (!Visible) return;
        if (!_loading && Time.unscaledTime >= _nextFleet) StartCoroutine(LoadFleet());
        if (Time.unscaledTime >= _nextQueue) StartCoroutine(LoadQueue());
        foreach (var s in _list)
        {
            if (s.printing && s.toolhead != null)
            {
                s.phase += Time.deltaTime * 2.2f;
                var p = s.toolhead.localPosition;
                s.toolhead.localPosition = new Vector3(Mathf.Sin(s.phase) * 0.045f, p.y, p.z);
            }
            if (s.camera && !s.fetching && Time.unscaledTime >= s.shotAt) StartCoroutine(LoadShot(s));
        }
    }

    UnityWebRequest Get(string path)
    {
        var req = UnityWebRequest.Get(Http() + path);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 20;
        return req;
    }

    IEnumerator LoadFleet()
    {
        _loading = true;
        using (var req = Get("/api/printers"))
        {
            yield return req.SendWebRequest();
            _loading = false;
            _nextFleet = Time.unscaledTime + 5f;
            if (_root == null) yield break;
            if (req.result != UnityWebRequest.Result.Success)
            {
                _label.text = "Print farm · couldn't reach Jarvis";
                yield break;
            }
            var res = JObject.Parse(req.downloadHandler.text);
            _materials.Clear();
            foreach (var m in res["materials"] as JArray ?? new JArray()) _materials.Add((string)m);
            Draw(res["printers"] as JArray ?? new JArray());
        }
    }

    IEnumerator LoadQueue()
    {
        _nextQueue = Time.unscaledTime + 15f;
        using (var req = Get("/api/printers/queue"))
        {
            yield return req.SendWebRequest();
            if (req.result != UnityWebRequest.Result.Success) yield break;
            _jobs = JObject.Parse(req.downloadHandler.text)["jobs"] as JArray ?? new JArray();
            _queued = _jobs.Count(j => (string)j["status"] == "queued");
            if (_queuePanel != null) DrawQueue();
        }
    }

    IEnumerator LoadShot(Station s)
    {
        s.fetching = true;
        using (var req = Get($"/api/printers/{UnityWebRequest.EscapeURL(s.name)}/snapshot"))
        {
            yield return req.SendWebRequest();
            s.fetching = false;
            s.shotAt = Time.unscaledTime + (s.printing ? 3f : 15f);
            if (s.shot == null || req.result != UnityWebRequest.Result.Success) yield break;
            s.tex ??= new Texture2D(2, 2, TextureFormat.RGB24, false);
            if (!s.tex.LoadImage(req.downloadHandler.data, false)) yield break;
            s.shot.sharedMaterial.mainTexture = s.tex;
            s.shot.enabled = true;
        }
    }

    void Draw(JArray printers)
    {
        // Home first, then the office; a gap between the two.
        var ordered = printers.OrderBy(p => (string)p["location"] == "home" ? 0 : (string)p["location"] == "office" ? 1 : 2)
                              .ThenBy(p => (string)p["name"]).ToList();
        var layout = string.Join("|", ordered.Select(p => $"{p["name"]}:{p["location"]}:{(bool?)p["camera"] == true}"));
        if (layout != _layout)
        {
            _layout = layout;
            Rebuild(ordered);
        }
        int printing = 0, idle = 0, attention = 0, offline = 0;
        for (var i = 0; i < ordered.Count && i < _list.Count; i++)
        {
            var st = (string)ordered[i]["state"];
            if (st == "printing") printing++;
            else if (st == "offline") offline++;
            else if (st == "paused" || st == "error") attention++;
            else idle++;
            Fill(_list[i], ordered[i]);
        }
        var parts = new List<string> { $"{ordered.Count} printers" };
        if (printing > 0) parts.Add($"<color={Ui.Hex(Ui.Green)}>{printing} printing</color>");
        if (attention > 0) parts.Add($"<color={Ui.Hex(Ui.Amber)}>{attention} need you</color>");
        if (idle > 0) parts.Add($"{idle} idle");
        if (offline > 0) parts.Add($"<color={Ui.Hex(Ui.Dim)}>{offline} offline</color>");
        parts.Add(_queued > 0 ? $"{_queued} in the queue" : "queue empty");
        if (Time.unscaledTime >= _pinnedNote) _label.text = "Print farm · " + string.Join(" · ", parts);
    }

    void Rebuild(List<JToken> ordered)
    {
        foreach (var s in _list)
        {
            if (s.tex != null) Destroy(s.tex);
            Destroy(s.partMat);
            Destroy(s.stripMat);
        }
        _list.Clear();
        for (var i = _stations.childCount - 1; i >= 0; i--) Destroy(_stations.GetChild(i).gameObject);

        var groups = ordered.Select(p => (string)p["location"] ?? "").Distinct().Count();
        var width = (ordered.Count - 1) * Spacing + (groups - 1) * GroupGap;
        var x = -width * 0.5f;
        string lastLoc = null;
        foreach (var p in ordered)
        {
            var loc = (string)p["location"] ?? "";
            if (lastLoc != null && loc != lastLoc) x += GroupGap;
            if (loc != lastLoc)
                Ui.Label(_stations, loc == "" ? "elsewhere" : loc.ToUpperInvariant(), new Vector3(x - CardW * 0.5f, CardY + CardH * 0.5f + 0.035f, 0f), 0.016f, Ui.Accent);
            lastLoc = loc;
            _list.Add(MakeStation((string)p["name"], (bool?)p["camera"] == true, x));
            x += Spacing;
        }
    }

    Transform Block(Transform parent, string name, Vector3 pos, Vector3 size, Material mat)
    {
        var go = GameObject.CreatePrimitive(PrimitiveType.Cube);
        go.name = name;
        Destroy(go.GetComponent<Collider>());
        go.transform.SetParent(parent, false);
        go.transform.localPosition = pos;
        go.transform.localScale = size;
        var r = go.GetComponent<Renderer>();
        r.sharedMaterial = mat;
        r.shadowCastingMode = UnityEngine.Rendering.ShadowCastingMode.Off;
        r.receiveShadows = false;
        return go.transform;
    }

    Material Mat(Color c)
    {
        var m = _shader != null ? new Material(_shader) : new Material(Ui.ModelMat);
        m.SetColor("_Color", c);
        if (m.HasProperty("_BaseColor")) m.SetColor("_BaseColor", c);
        return m;
    }

    // Shared by every station: the frame doesn't change colour.
    Material _frame, _bed, _dark;

    Station MakeStation(string name, bool camera, float x)
    {
        _frame ??= Mat(new Color(0.78f, 0.8f, 0.83f));
        _bed ??= Mat(new Color(0.12f, 0.12f, 0.13f));
        _dark ??= Mat(new Color(0.22f, 0.23f, 0.25f));
        var s = new Station { name = name, camera = camera, phase = x * 7f };
        s.root = Ui.Node(_stations, name, new Vector3(x, 0f, 0f));

        // The little Kobra 3: a bed slinger with an arch gantry. Its front faces him (-z).
        var model = Ui.Node(s.root, "model", Vector3.zero);
        Block(model, "base", new Vector3(0f, 0.0125f, 0f), new Vector3(0.17f, 0.025f, 0.15f), _dark);
        Block(model, "bed", new Vector3(0f, 0.029f, 0f), new Vector3(0.125f, 0.006f, 0.125f), _bed);
        Block(model, "upright L", new Vector3(-0.078f, 0.115f, 0.01f), new Vector3(0.012f, 0.18f, 0.024f), _frame);
        Block(model, "upright R", new Vector3(0.078f, 0.115f, 0.01f), new Vector3(0.012f, 0.18f, 0.024f), _frame);
        Block(model, "top", new Vector3(0f, 0.211f, 0.01f), new Vector3(0.168f, 0.012f, 0.024f), _frame);
        s.partMat = Mat(Ui.Amber);
        s.part = Block(model, "part", new Vector3(0f, 0.032f, 0f), new Vector3(0.05f, 0.001f, 0.05f), s.partMat);
        s.gantry = Ui.Node(model, "gantry", new Vector3(0f, 0.05f, 0.01f));
        Block(s.gantry, "beam", Vector3.zero, new Vector3(0.146f, 0.01f, 0.014f), _frame);
        s.toolhead = Block(s.gantry, "toolhead", new Vector3(0f, -0.004f, -0.016f), new Vector3(0.03f, 0.036f, 0.024f), _dark);
        s.stripMat = Mat(Ui.Dim);
        var strip = Block(model, "status strip", new Vector3(0f, 0.0125f, -0.0755f), new Vector3(0.15f, 0.008f, 0.002f), s.stripMat);
        s.strip = strip.GetComponent<Renderer>();

        // The card above it.
        var card = Ui.Node(s.root, "card", new Vector3(0f, CardY, 0f));
        Ui.Quad(card, "bg", Vector3.zero, new Vector2(CardW, CardH), Ui.Bg, order: 0);
        const float L = -CardW * 0.5f + 0.012f;
        var top = CardH * 0.5f - 0.01f;
        s.title = Ui.Label(card, name, new Vector3(L, top, -0.002f), 0.02f, Ui.Text);
        s.state = Ui.Label(card, "", new Vector3(L, top - 0.03f, -0.002f), 0.022f, Ui.Dim);
        var barY = top - 0.067f;
        Ui.Quad(card, "bar bg", new Vector3(0f, barY, -0.001f), new Vector2(CardW - 0.024f, 0.012f), Ui.BgLight);
        s.bar = Ui.Node(card, "bar", new Vector3(L, barY, -0.0015f));
        s.barFill = Ui.Quad(s.bar, "fill", new Vector3(0.5f, 0f, 0f), new Vector2(1f, 0.012f), Ui.Green, order: 2);
        s.bar.localScale = new Vector3(0.0001f, 1f, 1f);
        s.line1 = Ui.Label(card, "", new Vector3(L, barY - 0.014f, -0.002f), 0.016f, Ui.Text);
        s.line2 = Ui.Label(card, "", new Vector3(L, barY - 0.036f, -0.002f), 0.016f, Ui.Dim);
        s.line3 = Ui.Label(card, "", new Vector3(L, barY - 0.058f, -0.002f), 0.016f, Ui.Dim);
        s.line4 = Ui.Label(card, "", new Vector3(L, barY - 0.08f, -0.002f), 0.016f, Ui.Dim);
        // Two buttons whose meaning follows the state (Controls decides), each in its own node so
        // hiding one hides its text too.
        var by = -CardH * 0.5f + 0.026f;
        var bw = (CardW - 0.03f) * 0.5f;
        s.a = Ui.Button(Ui.Node(card, "button A", new Vector3(-bw * 0.5f - 0.005f, by, -0.002f)), "", Vector3.zero,
                        new Vector2(bw, 0.036f), () => { if (!s.busy) s.aAct?.Invoke(); }, Ui.BgLight, 0.016f);
        s.b = Ui.Button(Ui.Node(card, "button B", new Vector3(bw * 0.5f + 0.005f, by, -0.002f)), "", Vector3.zero,
                        new Vector2(bw, 0.036f), () => { if (!s.busy) s.bAct?.Invoke(); }, Ui.BgLight, 0.016f);

        if (camera)
        {
            // Its camera sits on the card's top edge; tap for the live stream.
            var shotSize = new Vector2(CardW, CardW * 9f / 16f);
            var b = Ui.Button(s.root, "", new Vector3(0f, CardY + CardH * 0.5f + shotSize.y * 0.5f + 0.06f, 0f), shotSize,
                              () => OpenCamera?.Invoke("printer-" + name, name), Ui.BgLight);
            s.shot = b.GetComponent<Renderer>();
            s.shot.sharedMaterial = new Material(Ui.VideoMat);
            s.shot.enabled = false;
            b.SetTextured();
        }
        return s;
    }

    static Color StateColor(string state, bool heating) => state switch
    {
        "printing" => Ui.Green,
        "paused" => Ui.Amber,
        "error" => Ui.Red,
        "offline" => new Color(0.3f, 0.32f, 0.35f),
        "finished" => Ui.Accent,
        _ => heating ? Ui.Amber : Ui.AccentDim,
    };

    static Color FilamentColor(string material)
    {
        var m = (material ?? "").ToLowerInvariant();
        if (m.Contains("petg")) return new Color(1f, 0.55f, 0.15f);
        if (m.Contains("pla")) return new Color(0.35f, 0.85f, 0.55f);
        if (m.Contains("abs")) return new Color(0.9f, 0.3f, 0.3f);
        if (m.Contains("tpu")) return new Color(0.7f, 0.5f, 0.95f);
        return new Color(0.9f, 0.9f, 0.9f);
    }

    static string Duration(int? minutes)
    {
        if (!minutes.HasValue) return null;
        var m = minutes.Value;
        return m >= 60 ? $"{m / 60}h {m % 60:00}m" : $"{m}m";
    }

    static int? Int(JToken t) => t == null || t.Type == JTokenType.Null ? (int?)null : (int)(float)t;
    static float? Num(JToken t) => t == null || t.Type == JTokenType.Null ? (float?)null : (float)t;

    void Fill(Station s, JToken p)
    {
        s.last = p;
        Controls(s, p);
        var state = (string)p["state"] ?? "unknown";
        var nozzle = p["nozzle"];
        var bed = p["bed"];
        var nT = Int(nozzle?["target"]) ?? 0;
        var bT = Int(bed?["target"]) ?? 0;
        var heating = state != "printing" && (nT > 0 || bT > 0);
        var color = StateColor(state, heating);
        var progress = Num(p["progress"]);
        var job = p["job"] as JObject;
        var material = (string)p["filament"];                // what Jarvis has as loaded (routes/printers.py)

        s.printing = state == "printing";
        s.stripMat.SetColor("_Color", color);
        s.stripMat.SetColor("_Emit", color * 0.6f);

        // The part on the bed: grows with the print, stays at full height once it's done (still on the bed).
        var shown = state == "printing" || state == "paused" ? Mathf.Clamp01((progress ?? 0f) / 100f)
                  : state == "finished" ? 1f : 0f;
        var h = Mathf.Max(0.001f, shown * PartMax);
        s.part.gameObject.SetActive(shown > 0f);
        s.part.localScale = new Vector3(0.05f, h, 0.05f);
        s.part.localPosition = new Vector3(0f, 0.032f + h * 0.5f, 0f);
        s.partMat.SetColor("_Color", FilamentColor(material));
        var gy = 0.032f + h + 0.012f;
        s.gantry.localPosition = new Vector3(0f, Mathf.Max(0.05f, gy), 0.01f);
        if (!s.printing) s.toolhead.localPosition = new Vector3(0f, -0.004f, -0.016f);

        // The card.
        var stateText = state switch
        {
            "printing" => $"Printing  {progress ?? 0:0}%",
            "paused" => $"Paused  {progress ?? 0:0}%",
            "finished" => "Finished",
            "cancelled" => "Cancelled",
            "idle" => heating ? "Heating" : "Idle",
            "offline" => "Offline",
            "error" => "Error",
            "starting" => "Starting up",
            _ => state,
        };
        s.state.text = stateText;
        s.state.color = color;
        var frac = state == "printing" || state == "paused" ? Mathf.Clamp01((progress ?? 0f) / 100f) : state == "finished" ? 1f : 0f;
        s.bar.localScale = new Vector3(Mathf.Max(0.0001f, frac * (CardW - 0.024f)), 1f, 1f);
        Ui.SetColor(s.barFill, color);

        if (state == "offline")
        {
            s.line1.text = "Jarvis can't reach it.";
            s.line2.text = Ui.Clip((string)p["why"] ?? "", 30);
            s.line3.text = "";
            s.line4.text = "";
            return;
        }
        var bits = new List<string>();
        var layer = Int(p["layer"]);
        var layers = Int(p["layers"]);
        if (layer.HasValue && (state == "printing" || state == "paused"))
            bits.Add(layers.HasValue ? $"Layer {layer}/{layers}" : $"Layer {layer}");
        var left = Duration(Int(p["remaining_min"]));
        if (left != null) bits.Add(left + " left");
        else if (state == "finished" && Int(p["elapsed_min"]).HasValue) bits.Add("took " + Duration(Int(p["elapsed_min"])));
        s.line1.text = bits.Count > 0 ? string.Join(" · ", bits) : (string)p["message"] is string msg && msg != "Printer is ready" ? Ui.Clip(msg, 30) : "";

        string Temp(string label, JToken t)
        {
            var now = Int(t?["temp"]) ?? 0;
            var target = Int(t?["target"]) ?? 0;
            return target > 0 ? $"{label} {now}/{target}°" : $"{label} {now}°";
        }
        s.line2.text = Temp("Nozzle", nozzle) + "   " + Temp("Bed", bed);

        var what = (string)job?["name"] ?? (string)p["file"];
        s.line3.text = string.IsNullOrEmpty(what) ? "" : Ui.Clip(what, 30);

        var clear = (bool?)p["bed_clear"] == true;
        var loaded = string.IsNullOrEmpty(material) ? "no filament set" : material.ToUpperInvariant().Replace("_", " ");
        s.line4.text = state == "printing" || state == "paused" ? loaded
                     : loaded + " · " + (clear ? $"<color={Ui.Hex(Ui.Green)}>bed clear</color>" : "bed not clear");
        if (s.note != null && Time.unscaledTime < s.noteUntil) s.line1.text = s.note;
    }

    // --- controls ----------------------------------------------------------------------------

    static void Set(UiButton b, string label, Color color)
    {
        b.transform.parent.gameObject.SetActive(label != null);
        if (label == null) return;
        b.SetLabel(label);
        b.SetColor(color);
    }

    static readonly Color Danger = new Color(0.45f, 0.14f, 0.12f, 0.95f);

    void Controls(Station s, JToken p)
    {
        var state = (string)p["state"] ?? "unknown";
        var name = UnityWebRequest.EscapeURL(s.name);
        if (s.busy)
        {
            Set(s.a, "…", Ui.BgLight);
            Set(s.b, null, Ui.BgLight);
            return;
        }
        var running = state == "printing" || state == "paused";
        if (running && Time.unscaledTime < s.confirmUntil)
        {
            Set(s.a, "Yes, cancel it", Danger);
            s.aAct = () =>
            {
                s.confirmUntil = 0f;
                StartCoroutine(Post(s, $"/api/printers/{name}/action", "{\"action\":\"cancel\"}", "Cancelling…"));
            };
            Set(s.b, "Keep printing", Ui.BgLight);
            s.bAct = () =>
            {
                s.confirmUntil = 0f;
                Refill(s);
            };
            return;
        }
        if (running)
        {
            var pause = state == "printing";
            Set(s.a, pause ? "Pause" : "Resume", pause ? Ui.BgLight : Ui.AccentDim);
            s.aAct = () => StartCoroutine(Post(s, $"/api/printers/{name}/action",
                                               pause ? "{\"action\":\"pause\"}" : "{\"action\":\"resume\"}",
                                               pause ? "Pausing…" : "Resuming…"));
            Set(s.b, "Cancel…", Ui.BgLight);
            s.bAct = () =>
            {
                s.confirmUntil = Time.unscaledTime + 8f;                // the question goes away by itself
                Refill(s);
            };
            return;
        }
        if (state == "offline" || state == "starting")
        {
            Set(s.a, null, Ui.BgLight);
            Set(s.b, null, Ui.BgLight);
            return;
        }
        // Idle, finished, cancelled, error. Only his own press marks a bed clear -- never inferred
        // (core/print_farm.py): the farm starts the next job on a clear bed.
        var clear = (bool?)p["bed_clear"] == true;
        Set(s.a, clear || p["job"] is JObject ? null : "Bed is clear", Ui.AccentDim);
        s.aAct = () => StartCoroutine(Post(s, $"/api/printers/{name}/bed-clear", "{}", "Bed clear. The next job can start here.",
                                           () => s.last["bed_clear"] = true));
        var mat = (string)p["filament"];
        Set(s.b, (string.IsNullOrEmpty(mat) ? "Set filament" : mat.ToUpperInvariant().Replace("_", " ")) + "  ›", Ui.BgLight);
        s.bAct = () =>
        {
            if (_materials.Count == 0) return;
            var next = _materials[(_materials.IndexOf(mat ?? "") + 1) % _materials.Count];
            StartCoroutine(Post(s, $"/api/printers/{name}/filament", "{\"material\":\"" + next + "\"}", null,
                                () => s.last["filament"] = next));
        };
    }

    void Refill(Station s)
    {
        if (s.last != null) Fill(s, s.last);
    }

    IEnumerator Post(Station s, string path, string json, string said, Action done = null)
    {
        s.busy = true;
        Refill(s);
        using (var req = new UnityWebRequest(Http() + path, "POST")
        {
            uploadHandler = new UploadHandlerRaw(System.Text.Encoding.UTF8.GetBytes(json)),
            downloadHandler = new DownloadHandlerBuffer(),
            timeout = 30,
        })
        {
            req.SetRequestHeader("Content-Type", "application/json");
            req.SetRequestHeader("Authorization", "Bearer " + Token());
            yield return req.SendWebRequest();
            s.busy = false;
            if (req.result == UnityWebRequest.Result.Success)
            {
                done?.Invoke();
                s.note = said == null ? null : $"<color={Ui.Hex(Ui.Accent)}>{said}</color>";
            }
            else
            {
                var why = req.downloadHandler?.text;
                try { why = (string)JObject.Parse(why)["detail"] ?? why; }
                catch (Exception) { why = req.error; }
                s.note = $"<color={Ui.Hex(Ui.Red)}>{Ui.Clip(why, 30)}</color>";
                Debug.Log($"[Jarvis] farm {path}: {req.responseCode} {why}");
            }
            s.noteUntil = Time.unscaledTime + 6f;
        }
        Refill(s);
        _nextFleet = Mathf.Min(_nextFleet, Time.unscaledTime + 1f);    // see what the printer does next
    }

    // --- the queue ---------------------------------------------------------------------------

    const float QueueW = 0.42f;

    void ToggleQueue()
    {
        if (_queuePanel != null)
        {
            Destroy(_queuePanel.gameObject);
            _queuePanel = null;
            return;
        }
        // To the right of the printers, turned a little towards him.
        var right = 0f;
        foreach (var s in _list) right = Mathf.Max(right, s.root.localPosition.x);
        _queuePanel = Ui.Node(_root, "queue", new Vector3(right + CardW * 0.5f + 0.05f + QueueW * 0.5f, CardY, -0.08f),
                              Quaternion.Euler(0f, 25f, 0f));
        DrawQueue();
        _nextQueue = 0f;
    }

    void DrawQueue()
    {
        for (var i = _queuePanel.childCount - 1; i >= 0; i--) Destroy(_queuePanel.GetChild(i).gameObject);
        var rows = Mathf.Min(_jobs.Count, 8);
        var top = CardH * 0.5f;
        var h = 0.065f + Mathf.Max(1, rows) * 0.05f;
        Ui.Quad(_queuePanel, "bg", new Vector3(0f, top - h * 0.5f, 0f), new Vector2(QueueW, h), Ui.Bg, order: 0);
        Ui.Quad(_queuePanel, "edge", new Vector3(0f, top - 0.002f, -0.0005f), new Vector2(QueueW, 0.004f), Ui.Accent);
        const float L = -QueueW * 0.5f + 0.012f;
        Ui.Label(_queuePanel, "Print queue", new Vector3(L, top - 0.012f, -0.002f), 0.02f, Ui.Text);
        var y = top - 0.05f;
        if (_jobs.Count == 0)
            Ui.Label(_queuePanel, "Nothing waiting. \"Print it\" from the studio,\nor ask Jarvis to queue a model.",
                     new Vector3(L, y + 0.01f, -0.002f), 0.015f, Ui.Dim);
        for (var i = 0; i < rows; i++)
        {
            var j = _jobs[i];
            var id = (int)j["id"];
            var status = (string)j["status"];
            var where = (string)j["printer"];
            var step = (string)j["step"];
            var detail = status == "queued"
                ? $"waiting · {((string)j["material"] ?? "any filament").ToUpperInvariant().Replace("_", " ")} · {(string)j["location"]}"
                : status + (string.IsNullOrEmpty(step) ? "" : $" ({step})") + (where != null ? " on " + where : "");
            var color = status == "printing" ? Ui.Green : status == "preparing" ? Ui.Amber : Ui.Text;
            Ui.Label(_queuePanel, $"#{id}  {Ui.Clip((string)j["name"], 26)}\n<color={Ui.Hex(Ui.Dim)}>{Ui.Clip(detail, 40)}</color>",
                     new Vector3(L, y + 0.012f, -0.002f), 0.015f, color);
            if (status == "queued")
                Ui.Button(_queuePanel, "Remove", new Vector3(QueueW * 0.5f - 0.05f, y - 0.004f, -0.002f), new Vector2(0.08f, 0.032f),
                          () => StartCoroutine(Drop(id)), Ui.BgLight, 0.014f);
            y -= 0.05f;
        }
    }

    IEnumerator Drop(int id)
    {
        using (var req = UnityWebRequest.Delete($"{Http()}/api/printers/queue/{id}"))
        {
            req.SetRequestHeader("Authorization", "Bearer " + Token());
            req.timeout = 20;
            yield return req.SendWebRequest();
            if (req.result != UnityWebRequest.Result.Success) Debug.Log($"[Jarvis] farm: drop job {id}: {req.responseCode} {req.error}");
        }
        _nextQueue = 0f;
    }

    /// Development: square it up to the headset's view (see DeskBoard.PlaceForView).
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 1.3f + Vector3.down * 0.25f;
        _root.rotation = Quaternion.LookRotation(Vector3.ProjectOnPlane(head.forward, Vector3.up), Vector3.up);
    }
}
