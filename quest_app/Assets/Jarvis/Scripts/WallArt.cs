// Wall art: metal prints designed for a real wall (Jack, 2026-10-26). Data and design live in Jarvis
// (core/wall_art.py); this hangs them on his wall.
//
// "Design for this wall" -> point at one corner of the area on the wall and pinch, then the opposite
//   corner (two separate pinches, or pinch and drag). Where the ray meets the wall comes from the headset's
//   depth sensing first (real surfaces, any wall -- the first try used only the room scan, and the wall
//   behind him wasn't in it, 2026-10-26), then the room scan, and only then his fingertips (touching the
//   wall). Each corner is marked as it's set, and anything that goes wrong is said on screen AND reported
//   to Jarvis (/wall/event) -- he'd told Jack "wall's drawn" when nothing had arrived. The area's size goes
//   to Jarvis, which fits real print sizes to it; the spot is pinned (RoomScale "wall:<project>")
// Each panel hangs 1 inch off the wall like a real floating metal print: the aluminium face (glossy white
//   base by default -- JarvisMetalPrint shader, with room lights fixed in the world so highlights slide
//   across it as he moves; that's the walk-around footage for reels), its 1 mm edge, the hanging block
//   behind it, and a soft shadow on the wall.
// Under the piece: what it is, the round, the price, and Earlier / Later to browse rounds. Grab the ≡ to
//   slide the whole piece along the wall. "Show / hide the wall art".
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using Meta.XR;
using Meta.XR.MRUtilityKit;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class WallArt : MonoBehaviour
{
    public Transform head;
    public HandInput input;
    public RoomScale room;
    public Func<string> Http, Token;
    public event Action<string> OnStatus;

    public bool Visible => _root != null;
    const float Inch = 0.0254f;
    const float Edge = 0.0011f;                  // 0.045" aluminium

    Transform _root, _panels;
    TextMesh _label;
    Shader _metal, _shadow;
    JObject _state;
    int _version = -1, _projectId = -1, _round;
    float _nextPoll, _layoutW, _layoutH;
    readonly Dictionary<int, Texture2D> _textures = new Dictionary<int, Texture2D>();
    readonly HashSet<int> _loading = new HashSet<int>();
    readonly List<(Material mat, int render)> _faces = new List<(Material, int)>();

    // drawing
    bool _drawing, _dragging, _haveA;
    Vector3 _a, _b, _normal;
    LineRenderer _drawRect;
    Transform _markA;
    string _source = "";
    EnvironmentRaycastManager _depth;

    void Start()
    {
        input.OnPinchDown += PinchDown;
        input.OnPinchHeld += PinchHeld;
        input.OnPinchUp += PinchUp;
        // Depth-sensed raycasts hit real walls the room scan never covered.
        if (EnvironmentRaycastManager.IsSupported)
            _depth = gameObject.AddComponent<EnvironmentRaycastManager>();
        else
            Debug.Log("[Jarvis] wall art: depth raycasting not supported here; room scan / touch only");
    }

    // --- show / hide ------------------------------------------------------------------------------

    public void Show()
    {
        if (!Visible) Build();
        _nextPoll = 0f;
    }

    public void Hide()
    {
        if (_root == null) return;
        Destroy(_root.gameObject);
        _root = null;
        _faces.Clear();
        _version = -1;
    }

    void Build()
    {
        _metal ??= Resources.Load<Shader>("JarvisMetalPrint") ?? Shader.Find("Jarvis/MetalPrint");
        _shadow ??= Resources.Load<Shader>("JarvisSoftShadow") ?? Shader.Find("Jarvis/SoftShadow");
        _root = new GameObject("WallArt").transform;
        _panels = Ui.Node(_root, "panels", Vector3.zero);
        PlaceRoot();
        var bar = Ui.Node(_root, "bar", Vector3.zero);
        _bar = bar;
        Ui.Quad(bar, "bg", Vector3.zero, new Vector2(0.62f, 0.07f), Ui.Bg, order: 0);
        _label = Ui.Label(bar, "Wall art · asking Jarvis…", new Vector3(-0.3f, 0.026f, -0.002f), 0.016f, Ui.Text);
        Ui.Button(bar, "◀ Earlier", new Vector3(-0.2f, -0.016f, -0.003f), new Vector2(0.12f, 0.03f), () => StartCoroutine(Choose(_round - 1)), Ui.BgLight, 0.012f);
        Ui.Button(bar, "Later ▶", new Vector3(-0.07f, -0.016f, -0.003f), new Vector2(0.12f, 0.03f), () => StartCoroutine(Choose(_round + 1)), Ui.BgLight, 0.012f);
        Ui.Button(bar, "Hide", new Vector3(0.24f, -0.016f, -0.003f), new Vector2(0.1f, 0.03f), Hide, Ui.BgLight, 0.012f);
        var grip = Ui.MakeGrabbable(Ui.Handle(bar, new Vector3(-0.34f, 0f, -0.002f), 0.06f), _root);
        grip.followHand = true;
        grip.scalable = false;
        // Slides along the wall: same plane, same facing.
        grip.Constrain = free =>
        {
            var plane = new Plane(_root.forward, _root.position);
            return new Pose(plane.ClosestPointOnPlane(free.position), _root.rotation);
        };
        grip.OnPlanted += _ => SavePin();
    }

    Transform _bar;

    /// Where the piece hangs: its pinned wall, else the wall he's looking at, else in front of him.
    void PlaceRoot()
    {
        if (_projectId > 0 && room != null && room.TryGet("wall:" + _projectId, out var pin))
        {
            _root.SetPositionAndRotation(pin.position, pin.rotation);
            return;
        }
        var ray = new Ray(head.position, head.forward);
        if (WallHit(ray, out var p, out var n))
        {
            var at = new Vector3(p.x, head.position.y, p.z) + n * 0.002f;
            _root.SetPositionAndRotation(at, Quaternion.LookRotation(-n, Vector3.up));
            return;
        }
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
        if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
        _root.SetPositionAndRotation(head.position + flat * 1.6f, Quaternion.LookRotation(flat, Vector3.up));
    }

    void SavePin()
    {
        if (_root == null || _projectId <= 0 || room == null) return;
        room.Pin("wall:" + _projectId, new Pose(_root.position, _root.rotation));
    }

    /// The wall this ray meets: depth sensing (any real surface), else the room scan.
    bool WallHit(Ray ray, out Vector3 point, out Vector3 normal)
    {
        point = normal = default;
        if (_depth != null && _depth.Raycast(ray, out var dh, 12f) && dh.status == EnvironmentRaycastHitStatus.Hit)
        {
            var n = dh.normalConfidence > 0.3f ? Vector3.ProjectOnPlane(dh.normal, Vector3.up) : Vector3.ProjectOnPlane(-ray.direction, Vector3.up);
            if (n.sqrMagnitude > 0.2f)
            {
                normal = n.normalized;
                if (Vector3.Dot(normal, -ray.direction) < 0f) normal = -normal;
                point = dh.point;
                _source = "depth";
                return true;
            }
        }
        var mruk = MRUK.Instance;
        var r = mruk != null ? mruk.GetCurrentRoom() : null;
        if (r == null || !r.Raycast(ray, 12f, out var hit, out _)) return false;
        normal = Vector3.ProjectOnPlane(hit.normal, Vector3.up);
        if (normal.sqrMagnitude < 0.25f) return false;                    // the floor or ceiling, not a wall
        normal.Normalize();
        if (Vector3.Dot(normal, -ray.direction) < 0f) normal = -normal;    // facing him
        point = hit.point;
        _source = "scan";
        return true;
    }

    // --- drawing the area -------------------------------------------------------------------------

    public void BeginDraw()
    {
        if (_drawing)
        {
            CancelDraw();
            OnStatus?.Invoke("Wall drawing cancelled.");
            return;
        }
        _drawing = true;
        _dragging = false;
        _haveA = false;
        input.Capture = true;
        // The room scan isn't loaded until something asks for it; load it (never asks him to scan).
        var mruk = MRUK.Instance;
        if (mruk != null && (mruk.Rooms == null || mruk.Rooms.Count == 0))
            _ = mruk.LoadSceneFromDevice(requestSceneCaptureIfNoDataFound: false);
        Debug.Log($"[Jarvis] wall draw started (depth {(_depth != null ? "on" : "off")}, scan rooms {mruk?.Rooms?.Count ?? 0})");
        OnStatus?.Invoke("Point at one corner of the area on the wall and pinch. Then the opposite corner.");
    }

    public void CancelDraw()
    {
        _drawing = false;
        _dragging = false;
        _haveA = false;
        input.Capture = false;
        if (_drawRect != null) Destroy(_drawRect.gameObject);
        _drawRect = null;
        if (_markA != null) Destroy(_markA.gameObject);
        _markA = null;
    }

    /// Said on screen and told to Jarvis, so neither of them is guessing.
    void Report(string text)
    {
        Debug.Log("[Jarvis] wall draw: " + text);
        OnStatus?.Invoke(text);
        StartCoroutine(Post("/api/headset/wall/event", "{\"text\":" + JsonQuote(text) + "}", null));
    }

    static string JsonQuote(string s) => "\"" + s.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"";

    bool Corner(bool right, Vector3 pinch, out Vector3 point, out Vector3 normal)
    {
        var ray = input.LastRay(right ? 1 : 0);
        if (ray.direction.sqrMagnitude > 0.5f && WallHit(ray, out point, out normal)) return true;
        // Nothing sensed: he's touching the wall -- the corner is the pinch, the wall faces him.
        _source = "touch";
        point = pinch;
        normal = Vector3.ProjectOnPlane(head.position - pinch, Vector3.up).normalized;
        return normal.sqrMagnitude > 0.5f;
    }

    void PinchDown(bool right, Vector3 p)
    {
        if (!_drawing) return;
        _drawRight = right;
        _dragging = true;
        if (_haveA)
        {
            // Second corner by a separate pinch: it's set when this pinch lets go.
            if (Corner(right, p, out var b, out _)) _b = b;
            DrawRect();
            return;
        }
        if (!Corner(right, p, out _a, out _normal))
        {
            Report("Couldn't find the wall there. Point straight at the wall and pinch again.");
            _dragging = false;
            return;
        }
        _b = _a;
        Mark(_a);
    }

    bool _drawRight;

    void PinchHeld(bool right, Vector3 p)
    {
        if (!_drawing || !_dragging || right != _drawRight) return;
        if (Corner(right, p, out var b, out _)) _b = b;
        DrawRect();
    }

    void Mark(Vector3 at)
    {
        if (_markA == null)
        {
            var ring = Fx.Ring(transform, "Wall corner", Ui.Accent, 0.004f, 24);
            ring.useWorldSpace = false;
            Fx.SetRadius(ring, 0.03f);
            _markA = ring.transform;
        }
        _markA.SetPositionAndRotation(at + _normal * 0.005f, Quaternion.LookRotation(-_normal));
    }

    void PinchUp(bool right, Vector3 p)
    {
        if (!_drawing || !_dragging || right != _drawRight) return;
        _dragging = false;
        if (Corner(right, p, out var b, out _)) _b = b;
        var wallRight = Vector3.Cross(_normal, Vector3.up).normalized;
        var w = Mathf.Abs(Vector3.Dot(_b - _a, wallRight));
        var h = Mathf.Abs(_b.y - _a.y);
        if (!_haveA && w < 0.12f && h < 0.12f)
        {
            // A pinch that didn't travel: that was the first corner on its own. Wait for the opposite one.
            _haveA = true;
            OnStatus?.Invoke($"First corner set ({_source}). Now point at the opposite corner and pinch.");
            return;
        }
        if (w < 0.25f || h < 0.2f)
        {
            Report(_source == "touch"
                ? "The wall wasn't sensed, so the corners came from your fingertips and the area was tiny. Point straight at the wall, or walk up and touch the corners."
                : $"That area is only {w / Inch:0} by {h / Inch:0} inches -- point at the opposite corner of the space and pinch again.");
            _haveA = true;
            return;
        }
        var plane = new Plane(_normal, _a);
        var centre = plane.ClosestPointOnPlane((_a + _b) * 0.5f) + _normal * 0.002f;
        CancelDraw();
        if (!Visible) Build();
        _root.SetPositionAndRotation(centre, Quaternion.LookRotation(-_normal, Vector3.up));
        Report($"Wall drawn: {w / Inch:0} by {h / Inch:0} inches (from {_source}).");
        StartCoroutine(SendArea(w / Inch, h / Inch));
    }

    void DrawRect()
    {
        if (_drawRect == null)
        {
            _drawRect = Ui.Line(transform, "WallDraw", Ui.Accent, 0.004f, loop: true);
            _drawRect.useWorldSpace = true;
        }
        var wallRight = Vector3.Cross(_normal, Vector3.up).normalized;
        var dx = Vector3.Dot(_b - _a, wallRight);
        var dy = _b.y - _a.y;
        var o = _a + _normal * 0.004f;
        _drawRect.positionCount = 4;
        _drawRect.SetPositions(new[] { o, o + wallRight * dx, o + wallRight * dx + Vector3.up * dy, o + Vector3.up * dy });
    }

    IEnumerator SendArea(float wIn, float hIn)
    {
        var body = "{\"width_in\":" + wIn.ToString("F1", CultureInfo.InvariantCulture) + ",\"height_in\":" +
                   hIn.ToString("F1", CultureInfo.InvariantCulture) + "}";
        yield return Post("/api/headset/wall/area", body, s =>
        {
            Apply(s);
            SavePin();
        });
    }

    // --- state from Jarvis ------------------------------------------------------------------------

    void Update()
    {
        if (_root == null) return;
        if (Time.unscaledTime >= _nextPoll)
        {
            _nextPoll = Time.unscaledTime + 2f;
            StartCoroutine(Poll());
        }
        var phase = Time.unscaledTime * 0.25f % 1f;
        foreach (var (mat, render) in _faces)
            if (mat != null && render < 0) mat.SetFloat("_Shimmer", phase);
    }

    IEnumerator Poll()
    {
        using (var req = UnityWebRequest.Get(Http() + "/api/headset/wall/state"))
        {
            req.SetRequestHeader("Authorization", "Bearer " + Token());
            req.timeout = 15;
            yield return req.SendWebRequest();
            if (_root == null) yield break;
            if (req.result != UnityWebRequest.Result.Success)
            {
                _label.text = "Wall art · couldn't reach Jarvis";
                yield break;
            }
            Apply(JObject.Parse(req.downloadHandler.text));
        }
    }

    void Apply(JObject s)
    {
        if (_root == null) return;
        _state = s;
        var project = s["project"] as JObject;
        if (project == null || project.Type == JTokenType.Null)
        {
            _label.text = "Wall art · tell Jarvis what this piece is for";
            return;
        }
        var pid = (int)project["id"];
        if (pid != _projectId)
        {
            _projectId = pid;
            if (room != null && room.TryGet("wall:" + pid, out var pin)) _root.SetPositionAndRotation(pin.position, pin.rotation);
        }
        _round = (int)project["round"];
        var title = (string)project["title"];
        var client = (string)project["client"];
        var price = (string)s["price"];
        var rendering = (bool?)s["rendering"] ?? false;
        var lastRound = s["last_round"] as JObject;
        var error = lastRound != null && lastRound["error"] != null && lastRound["error"].Type != JTokenType.Null
            ? (string)lastRound["error"] : null;
        _label.text = $"<b>{Ui.Clip(title, 28)}</b>{(string.IsNullOrEmpty(client) ? "" : " · " + Ui.Clip(client, 20))}" +
                      $" · round {_round}{(price != null ? " · " + price : "")}{(rendering ? " · <color=#ffb33a>rendering…</color>" : "")}" +
                      (error != null ? $"\n<color=#ff6b5c>Render failed: {Ui.Clip(error, 60)}</color>" : "");
        var version = (int)project["version"];
        if (version == _version) return;
        _version = version;
        Lay(s, (string)project["finish"]);
    }

    void Lay(JObject s, string finish)
    {
        foreach (Transform c in _panels) Destroy(c.gameObject);
        _faces.Clear();
        var layout = s["layout"] as JObject;
        var panels = s["panels"] as JArray;
        if (layout == null || panels == null || panels.Count == 0) return;
        _layoutW = (float)layout["width_in"] * Inch;
        _layoutH = (float)layout["height_in"] * Inch;
        var standoff = ((float?)s["standoff_in"] ?? 1f) * Inch;
        var fin = finish == "matte" ? 1f : finish == "brushed" ? 2f : 0f;
        // Room lights fixed in the world: a ceiling fixture out in front and above, a window to one side.
        var up = Vector3.up;
        var outward = -_root.forward;
        var l1 = _root.position + outward * 1.8f + up * 1.2f;
        var l2 = _root.position + outward * 1.3f + _root.right * 2.4f + up * 0.35f;
        foreach (var t in panels)
        {
            float x = (float)t["x"] * Inch, y = (float)t["y"] * Inch, w = (float)t["w"] * Inch, h = (float)t["h"] * Inch;
            var centre = new Vector3(-_layoutW * 0.5f + x + w * 0.5f, _layoutH * 0.5f - y - h * 0.5f, 0f);
            var node = Ui.Node(_panels, "panel " + t["i"], centre);
            // Shadow on the wall, a little low (the light is above).
            var sh = GameObject.CreatePrimitive(PrimitiveType.Quad);
            Destroy(sh.GetComponent<Collider>());
            sh.name = "shadow";
            sh.transform.SetParent(node, false);
            sh.transform.localPosition = new Vector3(0f, -0.012f, -0.001f);
            sh.transform.localScale = new Vector3(w + 0.07f, h + 0.07f, 1f);
            var shm = new Material(_shadow);
            shm.SetVector("_Inner", new Vector4(0.5f - 0.05f / (w + 0.07f), 0.5f - 0.05f / (h + 0.07f), 0, 0));
            shm.SetFloat("_Feather", 0.06f / Mathf.Min(w, h));
            shm.SetColor("_Color", new Color(0, 0, 0, 0.55f));
            sh.GetComponent<Renderer>().sharedMaterial = shm;
            // Hanging block behind the face (what stands it off the wall).
            Box(node, "standoff", new Vector3(0f, 0f, -standoff * 0.5f - 0.001f), new Vector3(w * 0.6f, h * 0.6f, standoff - 0.002f),
                new Color(0.12f, 0.12f, 0.13f));
            // The aluminium sheet's edge.
            Box(node, "edge", new Vector3(0f, 0f, -standoff - Edge * 0.5f), new Vector3(w, h, Edge), new Color(0.78f, 0.79f, 0.81f));
            // The printed face.
            var face = GameObject.CreatePrimitive(PrimitiveType.Quad);
            Destroy(face.GetComponent<Collider>());
            face.name = "print";
            face.transform.SetParent(node, false);
            face.transform.localPosition = new Vector3(0f, 0f, -standoff - Edge - 0.0002f);
            face.transform.localScale = new Vector3(w, h, 1f);
            var mat = new Material(_metal);
            mat.SetFloat("_Finish", fin);
            mat.SetVector("_Light1", l1);
            mat.SetVector("_Light2", l2);
            face.GetComponent<Renderer>().sharedMaterial = mat;
            var render = t["render"] != null ? (int)t["render"] : -1;
            if (render > 0)
            {
                var uv = t["uv"] as JArray;
                mat.SetVector("_UV", new Vector4((float)uv[0], (float)uv[1], (float)uv[2], (float)uv[3]));
                if (_textures.TryGetValue(render, out var tex)) Ready(mat, tex);
                else StartCoroutine(LoadImage(render, (string)t["image"]));
            }
            _faces.Add((mat, render));
        }
        _bar.localPosition = new Vector3(0f, -_layoutH * 0.5f - 0.07f, -standoff);
    }

    void Box(Transform parent, string name, Vector3 pos, Vector3 size, Color c)
    {
        var go = GameObject.CreatePrimitive(PrimitiveType.Cube);
        Destroy(go.GetComponent<Collider>());
        go.name = name;
        go.transform.SetParent(parent, false);
        go.transform.localPosition = pos;
        go.transform.localScale = size;
        var r = go.GetComponent<Renderer>();
        r.sharedMaterial = Ui.ModelMat;
        var mpb = new MaterialPropertyBlock();
        mpb.SetColor("_BaseColor", c);
        mpb.SetColor("_Color", c);
        r.SetPropertyBlock(mpb);
    }

    static void Ready(Material mat, Texture2D tex)
    {
        mat.SetTexture("_MainTex", tex);
        mat.SetFloat("_Ready", 1f);
    }

    IEnumerator LoadImage(int render, string path)
    {
        if (!_loading.Add(render)) yield break;
        using (var req = UnityWebRequest.Get(Http() + path + "?token=" + UnityWebRequest.EscapeURL(Token())))
        {
            req.timeout = 30;
            yield return req.SendWebRequest();
            _loading.Remove(render);
            if (req.result != UnityWebRequest.Result.Success) yield break;
            var tex = new Texture2D(2, 2, TextureFormat.RGBA32, true) { anisoLevel = 8, wrapMode = TextureWrapMode.Clamp };
            if (!tex.LoadImage(req.downloadHandler.data, false)) yield break;
            tex.Apply(true);
            _textures[render] = tex;
            foreach (var (mat, r) in _faces)
                if (r == render && mat != null) Ready(mat, tex);
        }
    }

    IEnumerator Choose(int round)
    {
        if (round < 1) yield break;
        yield return Post("/api/headset/wall/choose", "{\"round\":" + round + "}", Apply);
    }

    IEnumerator Post(string path, string json, Action<JObject> done)
    {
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
            if (req.result == UnityWebRequest.Result.Success) done?.Invoke(JObject.Parse(req.downloadHandler.text));
            else
            {
                var why = req.downloadHandler?.text;
                OnStatus?.Invoke("Wall art: " + (string.IsNullOrEmpty(why) ? req.error : Ui.Clip(why, 120)));
            }
        }
    }
}
