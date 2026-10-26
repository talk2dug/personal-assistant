// A web browser inside Jarvis: YouTube, streaming sites, datasheets -- a page on a floating screen,
// worked with the pointer like a tablet (tap to click, drag to scroll), keyboard from the Quest's.
//
// Jack (2026-10-11): "what if we put the video streaming in browser window that jarvis opens like an
// iFrame kinda thing". An app window (Prime, the Quest browser) opened over Jarvis takes the hands and
// the headset won't share them, so he lost Jarvis whenever something was playing. A page Jarvis draws
// itself leaves the hands -- and Look, the desk, everything -- with Jarvis.
//
// The page is an Android WebView on a private virtual display (Plugins/Android/JarvisWebView.java)
// whose surface is a Meta compositor layer, an underlay seen through a hole like VideoScreen's. Grab
// the bezel to move it; − / + resize.
using System;
using System.Collections.Concurrent;
using UnityEngine;

public class BrowserScreen : MonoBehaviour
{
    public Transform head;

    public bool Visible => _root != null;

    const int PxW = 1920, PxH = 1080, Dpi = 200;            // ~1536 CSS px wide: a desktop layout, readable
    // A desktop browser's: streaming sites send phones to their apps ("get the app") otherwise.
    const string DesktopAgent =
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36";

    public static readonly (string label, string url)[] Sites =
    {
        ("YouTube", "https://www.youtube.com"),
        ("Prime Video", "https://www.amazon.com/gp/video/storefront"),
        ("Netflix", "https://www.netflix.com"),
        ("Pluto TV", "https://pluto.tv/live-tv"),
        ("Twitch", "https://www.twitch.tv"),
    };

    Transform _root, _surfaceT;
    TextMesh _title, _status;
    OVROverlay _overlay;
    AndroidJavaObject _web;
    bool _attached, _down;
    string _url;
    float _width = 1.6f, _nextState;
    Pose? _planted;
    TouchScreenKeyboard _kb;
    string _kbText = "";
    readonly ConcurrentQueue<Action> _main = new ConcurrentQueue<Action>();

    public void Open(string url)
    {
        _url = url;
        if (!Visible) Build();
        else Call("load", url);
    }

    // --- the layout ---------------------------------------------------------------------------

    void Build()
    {
        _root = new GameObject("Browser").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.SetPositionAndRotation(head.position + flat * 1.7f + Vector3.up * 0.05f, Quaternion.LookRotation(flat, Vector3.up));
        }
        var surface = new GameObject("surface");
        _surfaceT = surface.transform;
        _surfaceT.SetParent(_root, false);
        _overlay = surface.AddComponent<OVROverlay>();
        _overlay.currentOverlayType = OVROverlay.OverlayType.Underlay;   // behind the panels, as VideoScreen
        _overlay.compositionDepth = 1;                                      // the video player is 0
        _overlay.currentOverlayShape = OVROverlay.OverlayShape.Quad;
        _overlay.isExternalSurface = true;
        _overlay.externalSurfaceWidth = PxW;
        _overlay.externalSurfaceHeight = PxH;
        _overlay.externalSurfaceObjectCreated = () => _main.Enqueue(Attach);
        Layout();
    }

    void Layout()
    {
        foreach (Transform c in _root)
            if (c != _surfaceT) Destroy(c.gameObject);
        var w = _width;
        var h = w * PxH / PxW;
        _surfaceT.localScale = new Vector3(w, h, 1f);
        _surfaceT.localPosition = new Vector3(0f, 0f, -0.002f);
        var bezel = Ui.Quad(_root, "bezel", new Vector3(0f, -0.03f, 0.004f), new Vector2(w + 0.04f, h + 0.13f), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bezel, _root).OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);

        // The page itself: a hole the layer shows through, and the surface the pointer works on.
        var hole = Ui.Quad(_root, "page", new Vector3(0f, 0f, -0.001f), new Vector2(w, h), Color.clear, order: 0);
        hole.sharedMaterial = Ui.HoleMat;
        hole.gameObject.layer = Ui.Layer;
        var box = hole.gameObject.AddComponent<BoxCollider>();
        box.size = new Vector3(1f, 1f, 0.005f);
        var page = hole.gameObject.AddComponent<PointerSurface>();
        page.OnDown += uv => Touch(0, uv);
        page.OnHover += uv =>
        {
            if (_down) Touch(2, uv);
        };
        page.OnUp += uv => Touch(1, uv);

        _title = Ui.Label(_root, _title != null ? _title.text : "", new Vector3(-w * 0.5f + 0.02f, h * 0.5f + 0.045f, -0.003f), 0.022f, Ui.Text);
        _status = Ui.Label(_root, _status != null ? _status.text : "Loading…", new Vector3(w * 0.5f - 0.02f, h * 0.5f + 0.045f, -0.003f), 0.018f, Ui.Dim, TextAnchor.UpperRight);
        var y = -h * 0.5f - 0.045f;
        var x = -w * 0.5f + 0.02f;
        void B(string label, Action a, float bw)
        {
            Ui.Button(_root, label, new Vector3(x + bw * 0.5f, y, -0.003f), new Vector2(bw, 0.055f), a, Ui.BgLight, 0.02f);
            x += bw + 0.008f;
        }
        B("Back", () => Call("back"), 0.09f);
        B("Fwd", () => Call("forward"), 0.08f);
        B("Reload", () => Call("reload"), 0.11f);
        x += 0.02f;
        foreach (var (label, url) in Sites)
        {
            var u = url;
            B(label, () => Open(u), 0.03f + label.Length * 0.014f);
        }
        x += 0.02f;
        B("Keyboard", OpenKeyboard, 0.13f);
        B("−", () => Resize(-0.3f), 0.055f);
        B("+", () => Resize(0.3f), 0.055f);
        B("×", Close, 0.055f);
    }

    void Resize(float delta)
    {
        _width = Mathf.Clamp(_width + delta, 0.9f, 4f);
        Layout();
    }

    // --- the page -----------------------------------------------------------------------------

    void Attach()
    {
        if (_attached || _overlay == null || _overlay.externalSurfaceObject == IntPtr.Zero) return;
#if UNITY_ANDROID && !UNITY_EDITOR
        try
        {
            using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
                _web = new AndroidJavaObject("com.swayze.jarvis.JarvisWebView", activity);
            var method = AndroidJNI.GetMethodID(AndroidJNI.GetObjectClass(_web.GetRawObject()), "open",
                "(Landroid/view/Surface;IIILjava/lang/String;Ljava/lang/String;)V");
            var url = AndroidJNI.NewStringUTF(_url ?? Sites[0].url);
            var agent = AndroidJNI.NewStringUTF(DesktopAgent);
            AndroidJNI.CallVoidMethod(_web.GetRawObject(), method, new[]
            {
                new jvalue { l = _overlay.externalSurfaceObject }, new jvalue { i = PxW }, new jvalue { i = PxH },
                new jvalue { i = Dpi }, new jvalue { l = url }, new jvalue { l = agent },
            });
            AndroidJNI.DeleteLocalRef(url);
            AndroidJNI.DeleteLocalRef(agent);
            _attached = true;
            Debug.Log("[Jarvis] browser: page attached");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] browser: " + e.Message);
            _status.text = "Couldn't start the browser.";
        }
#else
        _status.text = "The browser runs on the headset only.";
#endif
    }

    void Call(string method, params object[] args)
    {
        if (_web == null) return;
        try { _web.Call(method, args); }
        catch (Exception e) { Debug.LogWarning($"[Jarvis] browser {method}: {e.Message}"); }
    }

    // The pointer is a finger on the page: (0,0) top left for the page, bottom left for the surface.
    void Touch(int action, Vector2 uv)
    {
        if (action == 0) _down = true;
        if (action == 1) _down = false;
        Call("pointer", action, Mathf.Clamp01(uv.x), Mathf.Clamp01(1f - uv.y));
    }

    // The Quest's own keyboard (Jack, 2026-10-26: back to the built-in one -- it does move, by its
    // edge). It edits a text box; whatever changed in it is replayed into the page.
    public void OpenKeyboard()
    {
        _kbText = "";
        _kb = TouchScreenKeyboard.Open("", TouchScreenKeyboardType.Default, false, false, false, false, "Type into the page");
    }

    void PumpKeyboard()
    {
        if (_kb == null) return;
        var text = _kb.text ?? "";
        if (text != _kbText)
        {
            var common = 0;
            while (common < text.Length && common < _kbText.Length && text[common] == _kbText[common]) common++;
            for (var k = 0; k < _kbText.Length - common; k++) Call("key", 67);           // KEYCODE_DEL
            if (text.Length > common) Call("text", text.Substring(common));
            _kbText = text;
        }
        if (_kb.status == TouchScreenKeyboard.Status.Done) Call("key", 66);              // KEYCODE_ENTER
        if (_kb.status != TouchScreenKeyboard.Status.Visible) _kb = null;
    }

    void Update()
    {
        while (_main.TryDequeue(out var a))
        {
            try { a(); }
            catch (Exception e) { Debug.LogException(e); }
        }
        if (!Visible) return;
        if (!_attached) Attach();
        PumpKeyboard();
        // A controller's thumbstick scrolls, as on the desktop.
        var stick = OVRInput.Get(OVRInput.Axis2D.SecondaryThumbstick).y + OVRInput.Get(OVRInput.Axis2D.PrimaryThumbstick).y;
        if (Mathf.Abs(stick) > 0.5f && Time.frameCount % 4 == 0) Call("scroll", 0.5f, 0.5f, stick > 0 ? 1f : -1f);
        if (_web != null && Time.unscaledTime >= _nextState)
        {
            _nextState = Time.unscaledTime + 0.5f;
            try
            {
                var s = _web.Call<string>("state").Split('\n');
                _title.text = Ui.Clip(s[0], 60);
                var progress = int.TryParse(s[2], out var p) ? p : 100;
                _status.text = !string.IsNullOrEmpty(s[3]) ? "Couldn't load: " + Ui.Clip(s[3], 40)
                             : progress < 100 ? $"Loading {progress}%" : (s.Length > 4 && s[4] == "True" ? "Protected video" : "");
            }
            catch (Exception) { }
        }
    }

    void OnApplicationPause(bool paused) => Call("pause", paused);

    public void Media(bool play) => Call("media", play);

    public void Close()
    {
        if (_root == null) return;
        _planted = new Pose(_root.position, _root.rotation);
        Call("close");
        _web?.Dispose();
        _web = null;
        _attached = false;
        Destroy(_root.gameObject);
        _root = null;
        _overlay = null;
    }

    /// Development: square the screen up to the headset's view (see DeskBoard.PlaceForView).
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 1.9f + head.up * 0.05f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }
}
