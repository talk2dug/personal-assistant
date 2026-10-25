// A big floating screen that plays one video: a home video, a converted file, or a live channel.
//
// Playback is ExoPlayer (Plugins/Android/JarvisPlayer.java) drawing straight into a Meta compositor
// layer (OVROverlay external surface), not Unity's VideoPlayer: on Quest, Unity's player only opens
// seekable files ("Error opening extractor" on live TS, fragmented MP4 and HLS -- measured 2026-10-11),
// and the compositor layer is sharper than a texture too. Android's MediaPlayer came first and works,
// but took ~11.5 s to start a live channel.
// The layer is an UNDERLAY (behind the app, in front of passthrough, which the SDK pins to the back)
// seen through a depth-tested hole in the app's own image, so buttons, panels and pointer rays in front
// of the screen stay visible and usable. As an overlay it was drawn over all of them.
// Grab the bezel to move it; −/+ resize; ⏪ ⏩ jump 30 s.
using System;
using System.Collections.Concurrent;
using UnityEngine;

public class VideoScreen : MonoBehaviour
{
    public Transform head;

    public bool Visible => _root != null;
    /// Playing something from the private library (MediaView locks it again when this closes).
    public bool Private { get; private set; }
    public event Action OnClosed;

    Transform _root, _surfaceT;
    TextMesh _title, _status;
    OVROverlay _overlay;
    AndroidJavaObject _player;
    bool _prepared, _paused;
    string _url, _mode, _pendingUrl;
    double _offset;                                    // converted streams: where this run started (s)
    float _width = 1.6f, _volume = 0.8f;
    Pose? _planted;
    readonly ConcurrentQueue<Action> _main = new ConcurrentQueue<Action>();

    public void Play(string title, string url, string mode, bool isPrivate = false)
    {
        Private = isPrivate;
        _url = url;
        _mode = mode;
        _offset = 0;
        if (!Visible) Build();
        _title.text = title;
        Open(url);
    }

    // --- the layout ---------------------------------------------------------------------------

    void Build()
    {
        _root = new GameObject("VideoScreen").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.SetPositionAndRotation(head.position + flat * 1.8f + Vector3.up * 0.1f, Quaternion.LookRotation(flat, Vector3.up));
        }
        var surface = new GameObject("surface");
        _surfaceT = surface.transform;
        _surfaceT.SetParent(_root, false);
        _overlay = surface.AddComponent<OVROverlay>();
        _overlay.currentOverlayType = OVROverlay.OverlayType.Underlay;
        _overlay.compositionDepth = 0;               // passthrough is int.MaxValue: the very back
        _overlay.currentOverlayShape = OVROverlay.OverlayShape.Quad;
        _overlay.isExternalSurface = true;
        _overlay.externalSurfaceWidth = 1920;
        _overlay.externalSurfaceHeight = 1080;
        _overlay.externalSurfaceObjectCreated = () => _main.Enqueue(StartPending);
        Layout();
    }

    void Layout()
    {
        foreach (Transform c in _root)
            if (c != _surfaceT) Destroy(c.gameObject);
        var w = _width;
        var h = w * 9f / 16f;
        _surfaceT.localScale = new Vector3(w, h, 1f);
        _surfaceT.localPosition = new Vector3(0f, 0f, -0.002f);
        var bezel = Ui.Quad(_root, "bezel", new Vector3(0f, -0.03f, 0.004f), new Vector2(w + 0.04f, h + 0.13f), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bezel, _root).OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);
        // An opaque quad here hid the video entirely; the hole lets the underlay show.
        Ui.Quad(_root, "hole", new Vector3(0f, 0f, -0.001f), new Vector2(w, h), Color.clear, order: 0).sharedMaterial = Ui.HoleMat;
        _title = Ui.Label(_root, _title != null ? _title.text : "", new Vector3(-w * 0.5f + 0.02f, h * 0.5f + 0.045f, -0.003f), 0.022f, Ui.Text);
        _status = Ui.Label(_root, _status != null ? _status.text : "", new Vector3(w * 0.5f - 0.02f, h * 0.5f + 0.045f, -0.003f), 0.018f, Ui.Dim, TextAnchor.UpperRight);
        var y = -h * 0.5f - 0.045f;
        var x = -0.4f;
        void B(string label, Action a, float bw = 0.08f)
        {
            Ui.Button(_root, label, new Vector3(x + bw * 0.5f, y, -0.003f), new Vector2(bw, 0.055f), a, Ui.BgLight, 0.022f);
            x += bw + 0.008f;
        }
        B("⏪ 30", () => Jump(-30), 0.1f);
        B("⏯", TogglePause);
        B("30 ⏩", () => Jump(30), 0.1f);
        B("Vol −", () => Volume(-0.1f), 0.1f);
        B("Vol +", () => Volume(0.1f), 0.1f);
        B("−", () => Resize(-0.3f), 0.055f);
        B("+", () => Resize(0.3f), 0.055f);
        B("×", Close, 0.055f);
    }

    void Resize(float delta)
    {
        _width = Mathf.Clamp(_width + delta, 0.8f, 4f);
        Layout();
    }

    // --- the player -----------------------------------------------------------------------------
    // ExoPlayer (Plugins/Android/JarvisPlayer.java) into the layer's surface. It replaced MediaPlayer,
    // which buffered ~7.5 s of a live channel before starting, whatever we did (2026-10-11).

    float _openedAt, _nextPoll;
    bool _loggedPlaying, _loggedFirstFrame, _loggedError;
    double _position, _duration;

    void Open(string url)
    {
        _status.text = "Loading…";
        _prepared = false;
        _paused = false;
        _pendingUrl = url;                    // started as soon as the layer's surface exists
        _openedAt = Time.unscaledTime;
        _loggedPlaying = _loggedFirstFrame = _loggedError = false;
#if !(UNITY_ANDROID && !UNITY_EDITOR)
        _status.text = "Plays on the headset only.";
#endif
    }

    void StartPending()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        if (_pendingUrl == null || _overlay == null || _overlay.externalSurfaceObject == IntPtr.Zero) return;
        var url = _pendingUrl;
        _pendingUrl = null;
        try
        {
            if (_player == null)
                using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
                using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
                    _player = new AndroidJavaObject("com.swayze.jarvis.JarvisPlayer", activity);
            var method = AndroidJNI.GetMethodID(AndroidJNI.GetObjectClass(_player.GetRawObject()), "open",
                                                "(Landroid/view/Surface;Ljava/lang/String;Z)V");
            var jurl = AndroidJNI.NewStringUTF(url);
            AndroidJNI.CallVoidMethod(_player.GetRawObject(), method, new[]
            {
                new jvalue { l = _overlay.externalSurfaceObject }, new jvalue { l = jurl }, new jvalue { z = _mode == "live" },
            });
            AndroidJNI.DeleteLocalRef(jurl);
            _player.Call("setVolume", _volume);
            Debug.Log("[Jarvis] video: surface attached");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] video: " + e.Message);
            _status.text = "Couldn't start the player.";
        }
#endif
    }

    /// The player publishes its state; read it four times a second.
    void PollPlayer()
    {
        if (_player == null || Time.unscaledTime < _nextPoll) return;
        _nextPoll = Time.unscaledTime + 0.25f;
        string[] s;
        try { s = _player.Call<string>("state").Split('\n'); }
        catch (Exception) { return; }
        if (s.Length < 5) return;
        var state = int.Parse(s[0]);
        var playing = s[1] == "true";
        var first = s[2] == "true";
        _position = long.Parse(s[3]) / 1000.0;
        var dur = long.Parse(s[4]);
        _duration = dur < 0 ? -1 : dur / 1000.0;
        var error = s.Length > 5 ? s[5] : "";
        var since = Time.unscaledTime - _openedAt;
        if (!_loggedPlaying && playing)
        {
            _loggedPlaying = _prepared = true;
            Debug.Log($"[Jarvis] video: playing ({since:0.0}s)");
        }
        if (!_loggedFirstFrame && first)
        {
            _loggedFirstFrame = _prepared = true;
            Debug.Log($"[Jarvis] video: first frame on screen ({since:0.0}s)");
        }
        if (!string.IsNullOrEmpty(error))
        {
            if (!_loggedError) Debug.LogWarning("[Jarvis] video error " + error);
            _loggedError = true;
            _status.text = "Playback failed (" + error + ")";
        }
        else if (state == 4) _status.text = "Finished";
        else if (state == 2 && !_paused) _status.text = _loggedFirstFrame ? "Buffering…" : "Loading…";
        else if (_status.text.StartsWith("Loading") || _status.text.StartsWith("Buffering")) _status.text = "";
    }

    public void SetPaused(bool paused)
    {
        if (_paused != paused) TogglePause();
    }

    void TogglePause()
    {
        if (_player == null || !_prepared) return;
        _paused = !_paused;
        _player.Call("setPlaying", !_paused);
    }

    void Jump(double seconds)
    {
        if (_player == null || !_prepared || _mode == "live") return;
        if (_mode == "direct")
        {
            var to = Math.Max(0, _duration > 0 ? Math.Min(_duration - 1, _position + seconds) : _position + seconds);
            _player.Call("seekTo", (long)(to * 1000));
            return;
        }
        // A converted stream starts wherever we ask it to.
        _offset = Math.Max(0, _offset + _position + seconds);
        var sep = _url.Contains("?") ? "&" : "?";
        Open(_url + sep + "start=" + _offset.ToString("0.0", System.Globalization.CultureInfo.InvariantCulture));
    }

    void Volume(float delta)
    {
        _volume = Mathf.Clamp01(_volume + delta);
        _player?.Call("setVolume", _volume);
        _status.text = $"Volume {Mathf.RoundToInt(_volume * 100)}%";
    }

    void ReleasePlayer()
    {
        if (_player == null) return;
        try { _player.Call("release"); }
        catch (Exception) { }
        _player.Dispose();
        _player = null;
        _pendingUrl = null;
    }

    public void Close()
    {
        if (_root == null) return;
        _planted = new Pose(_root.position, _root.rotation);
        ReleasePlayer();
        Destroy(_root.gameObject);
        _root = null;
        _overlay = null;
        Private = false;
        OnClosed?.Invoke();
    }

    void Update()
    {
        while (_main.TryDequeue(out var a))
        {
            try { a(); }
            catch (Exception e) { Debug.LogException(e); }
        }
        StartPending();
        PollPlayer();
    }

    void OnDestroy() => ReleasePlayer();

    /// Development: square the screen up to the headset's view (see DeskBoard.PlaceForView).
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 1.9f + head.up * 0.05f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }
}
