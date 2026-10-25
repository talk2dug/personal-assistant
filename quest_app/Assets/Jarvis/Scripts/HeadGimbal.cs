// Head control of a gimbal (Jack, 2026-10-12: "I want to control a gimbal by moving my head").
// "Track my head" (or Gimbal on the wrist) takes where he's looking as the centre and streams his
// yaw / pitch / roll relative to it -- smoothed, with a small deadband -- to Jarvis about 50 times a
// second (/api/headset/gimbal), which relays them to the gimbal Pi (assistant/core/gimbal.py has the
// protocol; gimbal_node/ is the Pi side). The gimbal's camera opens head-locked in front of him, like
// FPV goggles: a window fixed in the room would slide out of view as soon as he turned to pan.
// Signs: yaw + = turned right, pitch + = tilted up, roll + = right ear down.
using System;
using Newtonsoft.Json.Linq;
using UnityEngine;

public class HeadGimbal : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;
    /// The gimbal's camera, when one is connected: open it (camera key) / close it (null).
    public Action<string> ShowCamera;

    public bool Tracking => _tracking;

    const float SendEvery = 0.02f;        // at most 50 updates a second
    const float KeepAlive = 0.25f;        // and at least 4 while he holds still (the Pi holds after 1 s of silence)
    const float Deadband = 0.15f;         // degrees: smaller changes aren't worth sending
    const float Smoothing = 0.04f;        // seconds: takes the jitter out of head tracking

    JarvisLink _link;
    bool _tracking, _connecting, _absent;
    Vector3 _centerFlat;
    float _centerPitch;
    float _yaw, _pitch, _roll;            // smoothed
    float _sentYaw, _sentPitch, _sentRoll, _lastSend;
    JArray _gimbals = new JArray();
    string _camera;
    Transform _hud;
    TextMesh _hudText;

    public void StartTracking()
    {
        Recenter();
        _tracking = true;
        _absent = false;
        BuildHud();
        EnsureLink();
        _link?.Send(new { type = "center" });
        UpdateCamera();
    }

    float _nextAttempt;

    /// Connect (or reconnect after a drop) the link to Jarvis's gimbal relay.
    async void EnsureLink()
    {
        if (_connecting || (_link != null && _link.Connected) || Time.unscaledTime < _nextAttempt) return;
        _connecting = true;
        _nextAttempt = Time.unscaledTime + 3f;
        _link?.Dispose();
        _link = new JarvisLink();
        _link.OnMessage += OnMessage;
        _link.OnClosed += _ => Debug.Log("[Jarvis] gimbal link closed");
        try
        {
            var url = Http().Replace("https://", "wss://").Replace("http://", "ws://") + "/api/headset/gimbal";
            await _link.Connect(url, Token());
            Debug.Log("[Jarvis] gimbal link up");
            if (_tracking) _link.Send(new { type = "center" });
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] gimbal link failed: " + e.Message);
        }
        finally
        {
            _connecting = false;
        }
    }

    public void StopTracking(string reason = "head control off")
    {
        if (!_tracking) return;
        _tracking = false;
        _link?.Send(new { type = "hold", reason });
        if (_hud != null) Destroy(_hud.gameObject);
        _hud = null;
        _camera = null;
        ShowCamera?.Invoke(null);
        Debug.Log("[Jarvis] head control off: " + reason);
    }

    /// Where he's looking now becomes straight ahead.
    public void Recenter()
    {
        var fwd = head.forward;
        var flat = Vector3.ProjectOnPlane(fwd, Vector3.up);
        _centerFlat = flat.sqrMagnitude > 1e-4f ? flat.normalized : Vector3.forward;
        _centerPitch = Mathf.Asin(Mathf.Clamp(fwd.y, -1f, 1f)) * Mathf.Rad2Deg;
        _yaw = _pitch = _roll = 0f;
        if (_tracking) _link?.Send(new { type = "center" });
    }

    void OnMessage(JObject msg)
    {
        if ((string)msg["type"] != "gimbals") return;
        _gimbals = msg["gimbals"] as JArray ?? new JArray();
        UpdateCamera();
    }

    void UpdateCamera()
    {
        if (!_tracking) return;
        string key = null;
        foreach (var g in _gimbals)
            if (!string.IsNullOrEmpty((string)g["camera"])) { key = (string)g["camera"]; break; }
        if (key == _camera) return;
        _camera = key;
        ShowCamera?.Invoke(key);
    }

    void Update()
    {
        _link?.Dispatch();
        if (!_tracking || head == null) return;
        if (_link == null || !_link.Connected) EnsureLink();

        // Headset off his head: the gimbal holds, and picks up again when he puts it back on.
        if (!OVRPlugin.userPresent)
        {
            if (!_absent) _link?.Send(new { type = "hold", reason = "headset taken off" });
            _absent = true;
            return;
        }
        _absent = false;

        var fwd = head.forward;
        var flat = Vector3.ProjectOnPlane(fwd, Vector3.up);
        var rawYaw = flat.sqrMagnitude > 1e-4f ? Vector3.SignedAngle(_centerFlat, flat.normalized, Vector3.up) : _yaw;
        var rawPitch = Mathf.Asin(Mathf.Clamp(fwd.y, -1f, 1f)) * Mathf.Rad2Deg - _centerPitch;
        var upRef = Vector3.ProjectOnPlane(Vector3.up, fwd);
        var rawRoll = upRef.sqrMagnitude > 1e-4f ? -Vector3.SignedAngle(upRef.normalized, head.up, fwd) : _roll;

        var k = 1f - Mathf.Exp(-Time.deltaTime / Smoothing);
        _yaw = Mathf.DeltaAngle(0f, _yaw + Mathf.DeltaAngle(_yaw, rawYaw) * k);
        _pitch += (rawPitch - _pitch) * k;
        _roll += (rawRoll - _roll) * k;

        var now = Time.unscaledTime;
        var moved = Mathf.Abs(Mathf.DeltaAngle(_sentYaw, _yaw)) >= Deadband || Mathf.Abs(_pitch - _sentPitch) >= Deadband
                    || Mathf.Abs(_roll - _sentRoll) >= Deadband;
        if (now - _lastSend >= SendEvery && (moved || now - _lastSend >= KeepAlive) && _link != null && _link.Connected)
        {
            // pitch_abs: vs the horizon, for a gimbal that tilts against it (look level -> camera level).
            _link.Send(new { type = "angles", yaw = Round(_yaw), pitch = Round(_pitch), roll = Round(_roll),
                             pitch_abs = Round(_pitch + _centerPitch) });
            _sentYaw = _yaw;
            _sentPitch = _pitch;
            _sentRoll = _roll;
            _lastSend = now;
        }
        UpdateHud();
    }

    static float Round(float v) => Mathf.Round(v * 100f) / 100f;

    void BuildHud()
    {
        if (_hud != null) return;
        _hud = new GameObject("GimbalHud").transform;
        _hudText = Ui.Label(_hud, "HEAD CONTROL", Vector3.zero, 0.022f, Ui.Accent, TextAnchor.MiddleCenter);
    }

    void UpdateHud()
    {
        if (_hud == null) return;
        // Head-locked, low in his view, out of the way of the camera window.
        _hud.SetPositionAndRotation(head.position + head.forward * 1.2f - head.up * 0.42f,
                                    Quaternion.LookRotation(head.forward, head.up));
        string gimbal;
        if (_link == null || !_link.Connected) gimbal = "connecting to Jarvis…";
        else if (_gimbals.Count == 0) gimbal = "no gimbal connected";
        else
        {
            var g = _gimbals[0];
            gimbal = (string)g["name"];
            var s = g["state"] as JObject;
            if (s != null) gimbal += $"  at {(float)s["yaw"]:+0;-0} / {(float)s["pitch"]:+0;-0}";
        }
        _hudText.text = $"HEAD CONTROL  ·  {gimbal}\nyaw {_yaw:+0;-0}°   pitch {_pitch:+0;-0}°   roll {_roll:+0;-0}°";
    }

    void OnDestroy() => _link?.Dispose();
}
