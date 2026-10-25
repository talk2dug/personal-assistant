// The media panel: Plex libraries as a thumbnail grid, live TV channels by category, and the
// streaming apps on the Quest (Netflix/YouTube/Prime are copy-protected, so those open in their
// own apps). Picking something plays it on the VideoScreen.
//
// The private library (Jack's personal videos) isn't shown or even sent until it's unlocked:
// three quick taps on the MEDIA title -- nothing marks the spot -- open a PIN pad (Jarvis keeps
// only a hash; assistant/core/private_media.py). It locks again when the panel or a private video
// closes, or the headset comes off.
// Data: /api/headset/media/* (assistant/core/media_hub.py).
using System;
using System.Collections;
using System.Collections.Generic;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class MediaView : MonoBehaviour
{
    public Transform head;
    public VideoScreen screen;
    public Func<string> Http, Token;
    public BrowserScreen Browser;                      // streaming sites open inside Jarvis

    public bool Visible => _root != null;

    const float W = 0.96f, H = 0.62f;
    const int Cols = 4, Rows = 3;

    Transform _root, _content, _tabs;
    TextMesh _heading;
    bool _unlocked;                                    // the private library is open on this headset
    public bool PrivateUnlocked => _unlocked;
    readonly HashSet<string> _privateTabs = new HashSet<string>();
    int _taps;
    float _firstTap = -10f;
    Transform _pad;
    TextMesh _padDots, _padMessage;
    string _padMode, _entry = "", _first, _current;
    JObject _home;
    string _tab = "";                                  // "lib:<key>", "live", "apps", "recent"
    string _group;
    int _page;
    Pose? _planted;
    readonly List<Texture2D> _textures = new List<Texture2D>();

    static readonly (string label, string package, string url)[] Apps =
    {
        ("YouTube", null, "https://www.youtube.com"),   // the YouTube VR app is immersive and would replace Jarvis
        ("Prime Video", "com.amazon.avod.thirdpartyclient", null),
        ("Pluto TV", "tv.pluto.oculus.pwa", null),
        ("ESPN", "com.espn.score_center", null),
        ("Bigscreen", "com.bigscreenvr.bigscreen", null),
        ("Netflix", null, "https://www.netflix.com"),
    };

    static MediaView _self;

    void Awake() => _self = this;

    void Start()
    {
        // A private video closing with the panel already gone: lock straight away.
        screen.OnClosed += () =>
        {
            if (!Visible) Lock();
        };
    }

    // Taking the headset off: nothing private is left on screen for whoever puts it on next.
    void OnApplicationPause(bool paused)
    {
        if (!paused) return;
        if (screen.Visible && screen.Private) screen.Close();
        if (Visible && _privateTabs.Contains(_tab)) Hide();
        Lock();
    }

    public void Toggle()
    {
        if (Visible) Hide();
        else Show();
    }

    public void Show(string tab = null)
    {
        if (!Visible) Build();
        StartCoroutine(LoadHome(tab));
    }

    public void Hide()
    {
        if (_root == null) return;
        ForgetPad();
        if (!(screen.Visible && screen.Private)) Lock();
        _planted = new Pose(_root.position, _root.rotation);
        ClearTextures();
        Destroy(_root.gameObject);
        _root = null;
    }

    /// Development: square the panel up to the headset's view (see DeskBoard.PlaceForView).
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 1.0f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }

    void Build()
    {
        _root = new GameObject("Media").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.SetPositionAndRotation(head.position + flat * 0.85f + Vector3.down * 0.12f, Quaternion.LookRotation(flat, Vector3.up));
        }
        var bg = Ui.Quad(_root, "bg", Vector3.zero, new Vector2(W, H), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bg, _root).OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);
        Ui.Quad(_root, "edge", new Vector3(0f, H * 0.5f - 0.002f, -0.0005f), new Vector2(W, 0.004f), Ui.Accent);
        Ui.Label(_root, "MEDIA", new Vector3(-W * 0.5f + 0.02f, H * 0.5f - 0.016f, -0.003f), 0.018f, Ui.Accent);
        // The way into the private library. Invisible, no hover, no flash.
        var secret = Ui.Button(_root, "", new Vector3(-W * 0.5f + 0.055f, H * 0.5f - 0.025f, -0.002f),
                               new Vector2(0.09f, 0.032f), SecretTap, Color.clear);
        secret.Silent = true;
        secret.name = "Button";
        _heading = Ui.Label(_root, "", new Vector3(-W * 0.5f + 0.2f, H * 0.5f - 0.016f, -0.003f), 0.016f, Ui.Dim);
        Ui.Button(_root, "×", new Vector3(W * 0.5f - 0.025f, H * 0.5f - 0.025f, -0.003f), new Vector2(0.034f, 0.034f), Hide, Ui.BgLight, 0.026f);
        _content = Ui.Node(_root, "content", new Vector3(0f, 0f, -0.003f));
        _tabs = Ui.Node(_root, "tabs", Vector3.zero);
    }

    IEnumerator LoadHome(string tab)
    {
        _heading.text = "Loading…";
        var req = Get("/api/headset/media/home");
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _heading.text = "Couldn't reach Jarvis for media.";
            yield break;
        }
        _home = JObject.Parse(req.downloadHandler.text);
        string first = null, priv = null;
        _privateTabs.Clear();
        foreach (var lib in _home["libraries"] as JArray ?? new JArray())
        {
            var key = "lib:" + (string)lib["id"];
            if ((bool?)lib["private"] == true)
            {
                _privateTabs.Add(key);
                priv ??= key;
            }
            else first ??= key;
        }
        _unlocked = priv != null;                     // the server only sends it while unlocked
        Tabs();
        if (tab == "private") tab = priv;
        Open(tab ?? first ?? "live");
    }

    UnityWebRequest Get(string path)
    {
        var req = UnityWebRequest.Get(Http() + path);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 30;
        return req;
    }

    UnityWebRequest Post(string path, string json)
    {
        var req = new UnityWebRequest(Http() + path, "POST")
        {
            uploadHandler = new UploadHandlerRaw(System.Text.Encoding.UTF8.GetBytes(json)),
            downloadHandler = new DownloadHandlerBuffer(),
            timeout = 20,
        };
        req.SetRequestHeader("Content-Type", "application/json");
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        return req;
    }

    void Tabs()
    {
        for (var i = _tabs.childCount - 1; i >= 0; i--) Destroy(_tabs.GetChild(i).gameObject);
        var x = -W * 0.5f + 0.02f;
        var y = H * 0.5f - 0.06f;
        var tabs = new List<(string, string)>();
        foreach (var lib in _home["libraries"] as JArray ?? new JArray())
        {
            var key = "lib:" + (string)lib["id"];
            tabs.Add((_privateTabs.Contains(key) ? "Private" : $"{lib["title"]} ({lib["count"]})", key));
        }
        tabs.Add(("Live TV", "live"));
        tabs.Add(("Apps", "apps"));
        foreach (var (label, key) in tabs)
        {
            var w = 0.03f + label.Length * 0.0105f;
            var k = key;
            Ui.Button(_tabs, label, new Vector3(x + w * 0.5f, y, -0.003f), new Vector2(w, 0.038f), () => Open(k), Ui.BgLight, 0.016f);
            x += w + 0.008f;
        }
        if (!_unlocked) return;
        Ui.Button(_tabs, "Lock", new Vector3(W * 0.5f - 0.095f, y, -0.003f), new Vector2(0.075f, 0.038f), Lock, Ui.BgLight, 0.016f);
        Ui.Button(_tabs, "Change PIN", new Vector3(W * 0.5f - 0.205f, y, -0.003f), new Vector2(0.125f, 0.038f),
                  () => Pad("current"), Ui.BgLight, 0.016f);
    }

    void Open(string tab)
    {
        if (tab != _tab)
        {
            _page = 0;
            if (tab != "live") _group = null;
        }
        _tab = tab;
        StopAllCoroutines();
        if (tab.StartsWith("lib:")) StartCoroutine(Library(tab.Substring(4)));
        else if (tab == "live") StartCoroutine(Live());
        else if (tab == "apps") ShowApps();
    }

    void ClearContent()
    {
        for (var i = _content.childCount - 1; i >= 0; i--) Destroy(_content.GetChild(i).gameObject);
        ClearTextures();
    }

    void ClearTextures()
    {
        foreach (var t in _textures)
            if (t != null) Destroy(t);
        _textures.Clear();
    }

    // --- a library: thumbnails --------------------------------------------------------------

    IEnumerator Library(string key)
    {
        ClearContent();
        var size = Cols * Rows;
        var req = Get($"/api/headset/media/library/{key}?start={_page * size}&size={size}");
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _heading.text = "Couldn't load that library.";
            yield break;
        }
        var data = JObject.Parse(req.downloadHandler.text);
        var total = (int)data["total"];
        var pages = Mathf.Max(1, (total + size - 1) / size);
        _heading.text = $"page {_page + 1} of {pages}";
        var items = data["items"] as JArray ?? new JArray();
        var tileW = 0.21f;
        var tileH = tileW * 9f / 16f;
        var left = -W * 0.5f + 0.03f;
        var top = H * 0.5f - 0.1f;
        for (var i = 0; i < items.Count; i++)
        {
            var it = items[i];
            var col = i % Cols;
            var row = i / Cols;
            var pos = new Vector3(left + col * (tileW + 0.022f) + tileW * 0.5f, top - row * (tileH + 0.05f) - tileH * 0.5f, 0f);
            var id = (string)it["id"];
            var title = (string)it["title"] ?? "";
            var type = (string)it["type"];
            var tile = Ui.Button(_content, "", pos, new Vector2(tileW, tileH),
                                 () => Pick(id, title, type), Ui.BgLight);
            Ui.Label(_content, Ui.Clip(title, 30), pos + new Vector3(-tileW * 0.5f, -tileH * 0.5f - 0.006f, 0f), 0.011f, Ui.Text);
            var thumb = (string)it["thumb"];
            if (!string.IsNullOrEmpty(thumb)) StartCoroutine(Thumb(tile, thumb));
        }
        Pager(pages);
    }

    IEnumerator Thumb(UiButton tile, string path)
    {
        var url = Http() + "/api/headset/media/thumb?w=384&h=216&path=" + UnityWebRequest.EscapeURL(path);
        var req = UnityWebRequestTexture.GetTexture(url, true);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        yield return req.SendWebRequest();
        if (tile == null || req.result != UnityWebRequest.Result.Success) yield break;
        var tex = DownloadHandlerTexture.GetContent(req);
        _textures.Add(tex);
        var r = tile.GetComponent<Renderer>();
        r.sharedMaterial = Ui.VideoMat;                // a textured, opaque quad
        var mpb = new MaterialPropertyBlock();
        mpb.SetTexture("_MainTex", tex);
        r.SetPropertyBlock(mpb);
        tile.SetTextured();
    }

    void Pick(string id, string title, string type)
    {
        if (type == "show" || type == "season")
        {
            StartCoroutine(Children(id, title));
            return;
        }
        StartCoroutine(PlayPlex(id));
    }

    IEnumerator Children(string id, string title)
    {
        ClearContent();
        _heading.text = title;
        var req = Get($"/api/headset/media/children/{id}");
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success) yield break;
        var items = JObject.Parse(req.downloadHandler.text)["items"] as JArray ?? new JArray();
        var y = H * 0.5f - 0.1f;
        foreach (var it in items)
        {
            var cid = (string)it["id"];
            var ct = (string)it["title"];
            var ctype = (string)it["type"];
            Ui.Button(_content, Ui.Clip(ct, 60), new Vector3(0f, y, 0f), new Vector2(W - 0.06f, 0.04f), () => Pick(cid, ct, ctype), Ui.BgLight, 0.015f);
            y -= 0.046f;
            if (y < -H * 0.5f + 0.05f) break;
        }
    }

    IEnumerator PlayPlex(string id)
    {
        var req = Get($"/api/headset/media/play/plex/{id}");
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
        {
            _heading.text = "Couldn't start that one.";
            yield break;
        }
        PlayFrom(JObject.Parse(req.downloadHandler.text));
    }

    void PlayFrom(JObject play)
    {
        var url = Http() + (string)play["url"];
        url += (url.Contains("?") ? "&" : "?") + "token=" + UnityWebRequest.EscapeURL(Token());
        screen.Play((string)play["title"], url, (string)play["mode"], (bool?)play["private"] == true);
        Hide();                          // like any player going full screen; the Media button brings it back
    }

    // --- the private library -------------------------------------------------------------------

    void SecretTap()
    {
        if (Time.time - _firstTap > 2.5f)
        {
            _firstTap = Time.time;
            _taps = 0;
        }
        if (++_taps < 3) return;
        _taps = 0;
        StartCoroutine(OpenPrivate());
    }

    IEnumerator OpenPrivate()
    {
        var req = Get("/api/headset/media/private");
        yield return req.SendWebRequest();
        if (_root == null || req.result != UnityWebRequest.Result.Success) yield break;
        var status = JObject.Parse(req.downloadHandler.text);
        if ((bool)status["unlocked"])
        {
            StartCoroutine(LoadHome("private"));
            yield break;
        }
        var wait = (int?)status["wait_s"] ?? 0;
        if (!(bool)status["pin_set"]) Pad("new1");
        else Pad("unlock", wait > 0 ? $"Too many tries. Try again in {Mathf.CeilToInt(wait / 60f)} min." : "");
    }

    /// Close the private library again (server and panel).
    public void Lock()
    {
        if (!_unlocked) return;
        _unlocked = false;
        var wasShowing = Visible && _privateTabs.Contains(_tab);
        if (wasShowing) ClearContent();
        var req = Post("/api/headset/media/private/lock", "{}");
        req.SendWebRequest().completed += _ =>
        {
            req.Dispose();
            if (Visible) StartCoroutine(LoadHome(wasShowing ? null : _tab));
        };
    }

    // The PIN pad. Its digits are shuffled every time it opens, so someone watching a cast of the
    // view can't learn the PIN from where the presses land, and its keys share one name so the
    // input log ("pressed Button pin") can't either.

    static string PadPrompt(string mode) => mode switch
    {
        "new1" => "Choose a PIN (4 to 8 digits)",
        "new2" => "Enter it again",
        "current" => "Your current PIN",
        _ => "PIN",
    };

    void Pad(string mode, string message = "")
    {
        ClosePad();
        if (_root == null) return;
        _padMode = mode;
        _entry = "";
        const float pw = 0.34f, ph = 0.46f;
        _pad = Ui.Node(_root, "pad", new Vector3(0f, -0.02f, -0.05f));
        var bg = Ui.Quad(_pad, "bg", Vector3.zero, new Vector2(pw, ph), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bg, _root);                   // also stops a pinch on the pad reaching the tiles behind it
        Ui.Quad(_pad, "edge", new Vector3(0f, ph * 0.5f - 0.002f, -0.0005f), new Vector2(pw, 0.004f), Ui.Accent);
        Ui.Label(_pad, PadPrompt(mode), new Vector3(-pw * 0.5f + 0.02f, ph * 0.5f - 0.02f, -0.003f), 0.016f, Ui.Text);
        _padDots = Ui.Label(_pad, "", new Vector3(0f, ph * 0.5f - 0.06f, -0.003f), 0.034f, Ui.Accent, TextAnchor.UpperCenter);
        _padMessage = Ui.Label(_pad, message, new Vector3(0f, ph * 0.5f - 0.115f, -0.003f), 0.013f, Ui.Amber, TextAnchor.UpperCenter);
        Ui.Button(_pad, "×", new Vector3(pw * 0.5f - 0.025f, ph * 0.5f - 0.025f, -0.003f), new Vector2(0.034f, 0.034f),
                  ForgetPad, Ui.BgLight, 0.026f);
        var digits = new List<string> { "0", "1", "2", "3", "4", "5", "6", "7", "8", "9" };
        for (var i = digits.Count - 1; i > 0; i--)
        {
            var j = UnityEngine.Random.Range(0, i + 1);
            (digits[i], digits[j]) = (digits[j], digits[i]);
        }
        var keys = digits.GetRange(0, 9);
        keys.Add("Del");
        keys.Add(digits[9]);
        keys.Add("OK");
        for (var i = 0; i < keys.Count; i++)
        {
            var k = keys[i];
            var pos = new Vector3(-0.105f + (i % 3) * 0.105f, ph * 0.5f - 0.17f - (i / 3) * 0.072f, -0.003f);
            var b = Ui.Button(_pad, k, pos, new Vector2(0.095f, 0.062f), () => PadKey(k),
                              k == "OK" ? Ui.AccentDim : Ui.BgLight, k.Length > 1 ? 0.02f : 0.03f);
            b.name = "Button pin";
        }
    }

    void PadKey(string k)
    {
        if (_pad == null) return;
        if (k == "OK")
        {
            PadOk();
            return;
        }
        if (k == "Del")
        {
            if (_entry.Length > 0) _entry = _entry.Substring(0, _entry.Length - 1);
        }
        else if (_entry.Length < 8) _entry += k;
        _padDots.text = string.Join(" ", new string('•', _entry.Length).ToCharArray());
        _padMessage.text = "";
    }

    void PadOk()
    {
        if (_entry.Length < 4)
        {
            _padMessage.text = "4 to 8 digits";
            return;
        }
        var entry = _entry;
        _entry = "";
        switch (_padMode)
        {
            case "unlock":
                StartCoroutine(SendPin("/api/headset/media/private/unlock", new JObject { ["pin"] = entry }, "unlock"));
                break;
            case "current":
                _current = entry;
                Pad("new1");
                break;
            case "new1":
                _first = entry;
                Pad("new2");
                break;
            case "new2":
                if (entry != _first)
                {
                    _first = null;
                    Pad("new1", "Those didn't match. Choose again.");
                    break;
                }
                var body = new JObject { ["pin"] = entry };
                if (_current != null) body["current"] = _current;
                StartCoroutine(SendPin("/api/headset/media/private/setup", body, _current != null ? "current" : "new1"));
                break;
        }
    }

    IEnumerator SendPin(string path, JObject body, string retryMode)
    {
        _padMessage.text = "…";
        var req = Post(path, body.ToString(Formatting.None));
        yield return req.SendWebRequest();
        var code = req.responseCode;
        var text = req.downloadHandler.text;
        req.Dispose();
        _first = _current = null;
        if (_root == null) yield break;
        if (code == 200)
        {
            ForgetPad();
            _unlocked = true;
            StartCoroutine(LoadHome("private"));
            yield break;
        }
        var wait = 0;
        try { wait = (int?)JObject.Parse(text)["wait_s"] ?? 0; }
        catch (Exception) { }
        Pad(retryMode, code == 429 ? $"Too many tries. Try again in {Mathf.CeilToInt(wait / 60f)} min."
                     : code == 403 ? "Wrong PIN."
                     : code == 400 ? "4 to 8 digits"
                     : "Couldn't reach Jarvis.");
    }

    void ClosePad()
    {
        if (_pad != null) Destroy(_pad.gameObject);
        _pad = null;
    }

    void ForgetPad()
    {
        ClosePad();
        _entry = "";
        _first = _current = null;
        _padMode = null;
    }

    // --- live TV ------------------------------------------------------------------------------

    IEnumerator Live()
    {
        ClearContent();
        // Category chips.
        var groups = _home["live_groups"] as JArray ?? new JArray();
        var x = -W * 0.5f + 0.03f;
        var y = H * 0.5f - 0.105f;
        foreach (var g in groups)
        {
            var name = (string)g["group"];
            var w = 0.025f + name.Length * 0.0095f;
            if (x + w > W * 0.5f - 0.02f) break;
            var n = name;
            Ui.Button(_content, name, new Vector3(x + w * 0.5f, y, 0f), new Vector2(w, 0.032f), () =>
            {
                _group = n;
                _page = 0;
                Open("live");
            }, n == _group ? Ui.AccentDim : Ui.BgLight, 0.013f);
            x += w + 0.006f;
        }
        const int per = 16;
        var q = $"/api/headset/media/live?start={_page * per}&size={per}" + (_group != null ? "&group=" + UnityWebRequest.EscapeURL(_group) : "");
        var req = Get(q);
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _heading.text = "Couldn't load live TV.";
            yield break;
        }
        var data = JObject.Parse(req.downloadHandler.text);
        var total = (int)data["total"];
        var pages = Mathf.Max(1, (total + per - 1) / per);
        _heading.text = $"{_group ?? "All channels"}  ·  page {_page + 1} of {pages}";
        var chans = data["channels"] as JArray ?? new JArray();
        var colW = (W - 0.08f) / 2f;
        for (var i = 0; i < chans.Count; i++)
        {
            var c = chans[i];
            var col = i / 8;
            var row = i % 8;
            var pos = new Vector3(-W * 0.5f + 0.03f + col * (colW + 0.02f) + colW * 0.5f, H * 0.5f - 0.16f - row * 0.046f, 0f);
            var uuid = (string)c["id"];
            Ui.Button(_content, Ui.Clip($"{c["number"],-5} {c["name"]}", 44), pos, new Vector2(colW, 0.04f),
                      () => StartCoroutine(PlayLive(uuid)), Ui.BgLight, 0.0145f);
        }
        Pager(pages);
    }

    IEnumerator PlayLive(string uuid)
    {
        var req = Get($"/api/headset/media/play/live/{uuid}");
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success) yield break;
        PlayFrom(JObject.Parse(req.downloadHandler.text));
    }

    // --- apps ---------------------------------------------------------------------------------

    void ShowApps()
    {
        ClearContent();
        // Inside Jarvis first: an app window takes the hands and the headset won't share them, a page
        // Jarvis draws keeps them (BrowserScreen). The Quest apps stay below for anything that needs them.
        _heading.text = "Plays inside Jarvis -- your hands and Jarvis stay with you";
        var sites = BrowserScreen.Sites;
        for (var i = 0; i < sites.Length; i++)
        {
            var (label, url) = sites[i];
            var pos = new Vector3(-0.3f + (i % 3) * 0.3f, H * 0.5f - 0.15f - (i / 3) * 0.11f, 0f);
            Ui.Button(_content, label, pos, new Vector2(0.27f, 0.09f), () => OpenSite(url), Ui.BgLight, 0.026f);
        }
        var y = H * 0.5f - 0.15f - ((sites.Length + 2) / 3) * 0.11f - 0.01f;
        Ui.Label(_content, "Their own Quest apps (these take your hands until you close them):",
                 new Vector3(-W * 0.5f + 0.03f, y, 0f), 0.014f, Ui.Dim);
        var apps = Array.FindAll(Apps, a => a.package != null);
        for (var i = 0; i < apps.Length; i++)
        {
            var (label, package, url) = apps[i];
            var pos = new Vector3(-0.33f + i * 0.22f, y - 0.06f, 0f);
            Ui.Button(_content, label + " app", pos, new Vector2(0.2f, 0.06f), () => Launch(package, url), Ui.BgLight, 0.017f);
        }
    }

    void OpenSite(string url)
    {
        if (Browser == null) return;
        Browser.Open(url);
        Hide();                          // like picking a video: the browser steps away
    }

    public static bool Launch(string package, string url)
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        try
        {
            using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
            {
                AndroidJavaObject intent;
                if (package != null)
                {
                    using (var pm = activity.Call<AndroidJavaObject>("getPackageManager"))
                        intent = pm.Call<AndroidJavaObject>("getLaunchIntentForPackage", package);
                    if (intent == null)
                    {
                        Debug.LogWarning("[Jarvis] app not installed: " + package);
                        return false;
                    }
                }
                else
                {
                    using (var uri = new AndroidJavaClass("android.net.Uri"))
                        intent = new AndroidJavaObject("android.content.Intent", "android.intent.action.VIEW",
                                                       uri.CallStatic<AndroidJavaObject>("parse", url));
                }
                activity.Call("startActivity", intent);
                intent.Dispose();
                Debug.Log("[Jarvis] opened " + (package ?? url));
                AppFocus.Watch();                        // hands come back once he's back at work
                if (_self != null) _self.Hide();        // like picking a video: the browser steps away
                // The app opens as a window over Jarvis and takes the hands; Jarvis keeps running behind
                // it (Jack, 2026-10-11: "I want to be able to play videos, or stream while working").
                // "Back to Jarvis" (TakeFocus) brings the hands back while the app keeps playing.
                return true;
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] couldn't open " + (package ?? url) + ": " + e.Message);
            return false;
        }
#else
        return false;
#endif
    }

    /// Give the hands back to Jarvis from an app window opened over it, which keeps playing: the
    /// headset hands input to one thing at a time, and an app window takes it when it opens.
    public static void TakeFocus()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        try
        {
            using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
            using (var am = activity.Call<AndroidJavaObject>("getSystemService", "activity"))
                am.Call("moveTaskToFront", activity.Call<int>("getTaskId"), 0);
            Debug.Log("[Jarvis] asked for the hands back");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] couldn't take focus back: " + e.Message);
        }
#endif
    }

    /// Open an app by the name he said ("youtube", "prime video", "netflix"...).
    public static bool LaunchByName(string name)
    {
        name = (name ?? "").ToLowerInvariant();
        // A site that plays inside Jarvis wins over its app ("open Prime Video", "open YouTube").
        if (_self != null && _self.Browser != null)
            foreach (var (label, url) in BrowserScreen.Sites)
                if (label.ToLowerInvariant().Contains(name) || name.Contains(label.ToLowerInvariant().Split(' ')[0]))
                {
                    _self.OpenSite(url);
                    return true;
                }
        foreach (var (label, package, url) in Apps)
            if (label.ToLowerInvariant().Contains(name) || name.Contains(label.ToLowerInvariant().Split(' ')[0]))
                return Launch(package, url);
        return false;
    }

    /// Development: play something straight away ("plex:358", "live:<uuid>").
    public void PlayTest(string what)
    {
        var parts = what.Split(new[] { ':' }, 2);
        if (parts.Length != 2) return;
        if (parts[0] == "url")
        {
            screen.Play("test", parts[1], "live");
            return;
        }
        if (parts[0] == "pad")                         // the PIN pad's layout; sends nothing
        {
            Show();
            Pad("unlock", "layout check");
            return;
        }
        StartCoroutine(parts[0] == "live" ? PlayLive(parts[1]) : PlayPlex(parts[1]));
    }

    void Pager(int pages)
    {
        if (pages <= 1) return;
        var y = -H * 0.5f + 0.03f;
        Ui.Button(_content, "‹ Prev", new Vector3(-0.1f, y, 0f), new Vector2(0.12f, 0.036f), () =>
        {
            _page = Mathf.Max(0, _page - 1);
            Open(_tab);
        }, Ui.BgLight, 0.015f);
        Ui.Button(_content, "Next ›", new Vector3(0.1f, y, 0f), new Vector2(0.12f, 0.036f), () =>
        {
            _page = Mathf.Min(pages - 1, _page + 1);
            Open(_tab);
        }, Ui.BgLight, 0.015f);
    }
}
