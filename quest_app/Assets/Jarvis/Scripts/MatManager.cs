// Mats: Jack's big white desk mousepads (~30" wide) as real surfaces to build and touch on
// (2026-10-13: "I want to use those as where I build things in 3D or use as a place to interact
// with UI at"). UI that lies on a real pad is UI you can feel: the press is your finger meeting the
// mat, not a guess in mid-air.
//
// Teaching one ("set up a mat", or "set up the build mat"): rest a fingertip still on three corners in
// turn -- front-left, front-right, back-left -- about a second each. That gives the surface, its size
// and which edge faces him. Each mat is an OVRSpatialAnchor (like the desk and the lamp pins), so it's
// where he left it next time. The rover builder settles onto the nearest mat.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Newtonsoft.Json;
using UnityEngine;

public class MatManager : MonoBehaviour
{
    public Transform head;
    public OVRSkeleton leftSkeleton, rightSkeleton;
    public OVRHand leftHand, rightHand;
    public event Action<string> OnStatus;

    public class Mat
    {
        public string name;
        public Transform anchor;            // centre of the mat, on its surface; forward = away from him
        public Vector2 size;                // width (left-right), depth (front-back), metres
        public string uuid;
    }

    public IReadOnlyList<Mat> Mats => _mats;
    public bool SettingUp => _corners != null;

    const string Key = "jarvis_mats";
    const float DwellSeconds = 1.0f;
    const float StillWithin = 0.006f;       // the fingertip must hold this still to count as a touch
    const float FingerAboveSurface = 0.004f; // the tracked tip sits a few mm above the pad it rests on
    static readonly string[] CornerNames = { "front-left", "front-right", "back-left" };
    const float MaxCornerRise = 0.03f;      // every corner within 3 cm of the first one's height
    const float MaxTiltDegrees = 8f;
    // Corners of a desk mat are far apart. (2026-10-13: a fingertip already resting when he said
    // "set the mat" took corner 1 at once, and the next pause 10 cm away took corner 2 -- the mat
    // came out "too small".) So a corner needs the finger to have gone somewhere since the prompt,
    // and to be at least this far from every corner so far.
    const float MinCornerGap = 0.2f;
    const float MustMove = 0.05f;
    Vector3? _promptTip;
    bool _moved;
    float _nextLevelWarn, _nextGapWarn;

    readonly List<Mat> _mats = new List<Mat>();
    List<Vector3> _corners;
    string _settingUpName;
    Vector3 _stillAt;
    float _stillSince;
    Transform _hud, _marker;
    TextMesh _hudText;
    readonly List<GameObject> _cornerMarks = new List<GameObject>();

    async void Start()
    {
        await Task.Yield();
        await Restore();
    }

    /// The mat nearest a point (within `within` metres of its centre), or null.
    public Mat Nearest(Vector3 point, float within = 2f)
    {
        Mat best = null;
        var bestDist = within;
        foreach (var m in _mats)
        {
            if (m.anchor == null) continue;
            var d = Vector3.Distance(point, m.anchor.position);
            if (d < bestDist)
            {
                bestDist = d;
                best = m;
            }
        }
        return best;
    }

    // --- teaching a mat --------------------------------------------------------------------------

    public void BeginSetup(string name = null)
    {
        // "set up the build mat" -> "Build Mat"; "the UI mat" -> "UI Mat"; no name -> "Mat 2".
        name = (name ?? "").Trim();
        _settingUpName = name.Length == 0 ? $"Mat {_mats.Count + 1}"
                       : (name.Length <= 2 ? name.ToUpperInvariant() : Title(name)) + " Mat";
        _corners = new List<Vector3>();
        _stillSince = Time.time;
        BuildHud();
        Prompt();
    }

    public void CancelSetup()
    {
        _corners = null;
        if (_hud != null) Destroy(_hud.gameObject);
        if (_marker != null) Destroy(_marker.gameObject);
        foreach (var g in _cornerMarks) Destroy(g);
        _cornerMarks.Clear();
    }

    static string Title(string s) => System.Globalization.CultureInfo.InvariantCulture.TextInfo.ToTitleCase(s.ToLowerInvariant());

    void Prompt()
    {
        _promptTip = null;
        _moved = false;
        var text = $"Setting up \"{_settingUpName}\"\nRest a fingertip on the {CornerNames[_corners.Count]} corner of the mat";
        if (_hudText != null) _hudText.text = text;
        OnStatus?.Invoke(text);
    }

    void Update()
    {
        if (_corners == null) return;
        PlaceHud();
        if (!Fingertip(out var tip))
        {
            _marker.gameObject.SetActive(false);
            _stillSince = Time.time;
            return;
        }
        _marker.gameObject.SetActive(true);
        _marker.position = tip;
        if (Vector3.Distance(tip, _stillAt) > StillWithin)
        {
            _stillAt = tip;
            _stillSince = Time.time;
        }
        // Not until the finger has gone somewhere since the prompt: where it already was is no corner.
        if (!_moved)
        {
            _promptTip ??= tip;
            if (Vector3.Distance(tip, _promptTip.Value) < MustMove)
            {
                _stillSince = Time.time;
                _marker.localScale = Vector3.one * 0.008f;
                return;
            }
            _moved = true;
        }
        var held = Mathf.Clamp01((Time.time - _stillSince) / DwellSeconds);
        _marker.localScale = Vector3.one * Mathf.Lerp(0.008f, 0.02f, held);
        if (held < 1f) return;
        // Corners must be well apart. Resting on the corner just set is simply ignored; a pause
        // somewhere else that's still close gets told why it didn't count.
        var nearest = _corners.Count == 0 ? float.MaxValue : _corners.Min(c => Vector3.Distance(c, tip));
        if (nearest < MinCornerGap)
        {
            if (nearest > 0.05f && Time.time >= _nextGapWarn)
            {
                var text = $"That's only {nearest * 100f:0} cm from the last corner -- the {CornerNames[_corners.Count]} corner of the mat is further over.";
                if (_hudText != null) _hudText.text = text;
                OnStatus?.Invoke(text);
                _nextGapWarn = Time.time + 3f;
            }
            _stillSince = Time.time;
            return;
        }
        // ...and level with the first: a finger pausing in mid-air on its way over isn't on the mat
        // (2026-10-13: two corners 22 cm above the first made a tilted 0.45 m "mat").
        if (_corners.Count > 0 && Mathf.Abs(tip.y - _corners[0].y) > MaxCornerRise)
        {
            if (Time.time >= _nextLevelWarn)
            {
                var text = $"That's {Mathf.Abs(tip.y - _corners[0].y) * 100f:0} cm off the first corner's height -- rest the fingertip on the mat itself.";
                if (_hudText != null) _hudText.text = text;
                OnStatus?.Invoke(text);
                _nextLevelWarn = Time.time + 3f;
            }
            _stillSince = Time.time;
            return;
        }
        _corners.Add(tip);
        var mark = GameObject.CreatePrimitive(PrimitiveType.Sphere);
        Destroy(mark.GetComponent<Collider>());
        mark.transform.position = tip;
        mark.transform.localScale = Vector3.one * 0.012f;
        Ui.SetColor(mark.GetComponent<Renderer>(), Ui.Accent);
        _cornerMarks.Add(mark);
        Debug.Log($"[Jarvis] mat corner {_corners.Count}: {tip:F3}");
        if (_corners.Count < 3)
        {
            Prompt();
            return;
        }
        Finish();
    }

    /// The index fingertip of whichever hand is tracked well (the right if both).
    bool Fingertip(out Vector3 tip)
    {
        tip = default;
        if (rightHand != null && rightHand.IsTracked && rightHand.IsDataHighConfidence && HandInput.Tip(rightSkeleton, false, out tip)) return true;
        if (leftHand != null && leftHand.IsTracked && leftHand.IsDataHighConfidence && HandInput.Tip(leftSkeleton, false, out tip)) return true;
        return false;
    }

    void Finish()
    {
        var fl = _corners[0];
        var fr = _corners[1];
        var bl = _corners[2];
        var across = fr - fl;
        var deep = bl - fl;
        var up = Vector3.Cross(deep, across).normalized;
        if (Vector3.Dot(up, Vector3.up) < 0f) up = -up;
        var right = Vector3.ProjectOnPlane(across, up).normalized;
        var forward = Vector3.Cross(right, up).normalized;            // away from him
        if (Vector3.Dot(forward, deep) < 0f) forward = -forward;
        var size = new Vector2(Vector3.Dot(across, right), Mathf.Abs(Vector3.Dot(deep, forward)));
        var center = fl + right * (size.x * 0.5f) + forward * (size.y * 0.5f) - up * FingerAboveSurface;
        var name = _settingUpName;
        CancelSetup();
        // A bad one starts over by itself, so he doesn't have to say "set the mat" again.
        string retry = null;
        if (size.x < 0.15f || size.y < 0.1f)
            retry = $"That came out {size.x * 39.37f:0}\" x {size.y * 39.37f:0}\" -- too small for a mat.";
        else if (Vector3.Angle(up, Vector3.up) > MaxTiltDegrees)
            retry = $"That came out tilted {Vector3.Angle(up, Vector3.up):0}° -- a corner wasn't on the mat.";
        if (retry != null)
        {
            Debug.Log($"[Jarvis] mat rejected: {retry}");
            BeginSetup(name.EndsWith(" Mat") ? name.Substring(0, name.Length - 4) : name);
            _settingUpName = name;
            var text = retry + " Again: " + CornerNames[0] + " corner first.";
            if (_hudText != null) _hudText.text = text;
            OnStatus?.Invoke(text);
            return;
        }
        _ = Place(name, center, Quaternion.LookRotation(forward, up), size);
    }

    // --- anchors ---------------------------------------------------------------------------------

    async Task Place(string name, Vector3 center, Quaternion rotation, Vector2 size)
    {
        var existing = _mats.FirstOrDefault(m => m.name == name);
        if (existing != null) await Forget(existing);
        var go = new GameObject("Mat " + name);
        go.transform.SetPositionAndRotation(center, rotation);
        var mat = new Mat { name = name, anchor = go.transform, size = size };
        _mats.Add(mat);
        Outline(mat, 3f);
        OnStatus?.Invoke($"\"{name}\" set: {size.x * 39.37f:0}\" x {size.y * 39.37f:0}\"");
        var anchor = go.AddComponent<OVRSpatialAnchor>();
        try
        {
            if (!await anchor.WhenLocalizedAsync()) throw new Exception("anchor did not localize");
            var saved = await anchor.SaveAnchorAsync();
            if (!saved.Success) throw new Exception("save failed: " + saved.Status);
            mat.uuid = anchor.Uuid.ToString();
            Persist();
            Debug.Log($"[Jarvis] mat \"{name}\" saved ({size.x:F2} x {size.y:F2} m) as {mat.uuid}");
        }
        catch (Exception e)
        {
            Debug.LogWarning($"[Jarvis] mat \"{name}\" not saved: {e.Message}");
        }
    }

    public async Task Forget(Mat mat)
    {
        _mats.Remove(mat);
        var anchor = mat.anchor != null ? mat.anchor.GetComponent<OVRSpatialAnchor>() : null;
        if (anchor != null && anchor.Created)
        {
            try { await anchor.EraseAnchorAsync(); }
            catch (Exception e) { Debug.LogWarning("[Jarvis] erasing mat anchor: " + e.Message); }
        }
        if (mat.anchor != null) Destroy(mat.anchor.gameObject);
        Persist();
    }

    public async void ForgetAll()
    {
        foreach (var m in _mats.ToList()) await Forget(m);
        OnStatus?.Invoke("Mats forgotten.");
    }

    void Persist()
    {
        var rows = _mats.Where(m => m.uuid != null)
                        .Select(m => new Dictionary<string, object> { ["name"] = m.name, ["uuid"] = m.uuid, ["w"] = m.size.x, ["d"] = m.size.y })
                        .ToList();
        PlayerPrefs.SetString(Key, JsonConvert.SerializeObject(rows));
        PlayerPrefs.Save();
    }

    async Task Restore()
    {
        List<Dictionary<string, object>> rows;
        try
        {
            rows = JsonConvert.DeserializeObject<List<Dictionary<string, object>>>(PlayerPrefs.GetString(Key, "[]")) ?? new List<Dictionary<string, object>>();
        }
        catch (Exception)
        {
            return;
        }
        var byUuid = new Dictionary<Guid, Dictionary<string, object>>();
        foreach (var r in rows)
            if (Guid.TryParse(r["uuid"]?.ToString(), out var g)) byUuid[g] = r;
        if (byUuid.Count == 0) return;
        try
        {
            var unbound = new List<OVRSpatialAnchor.UnboundAnchor>();
            var result = await OVRSpatialAnchor.LoadUnboundAnchorsAsync(byUuid.Keys, unbound);
            if (!result.Success) return;
            foreach (var ua in unbound)
            {
                if (!ua.Localized && !await ua.LocalizeAsync()) continue;
                var r = byUuid[ua.Uuid];
                var go = new GameObject("Mat " + r["name"]);
                var anchor = go.AddComponent<OVRSpatialAnchor>();
                ua.BindTo(anchor);
                _mats.Add(new Mat
                {
                    name = r["name"].ToString(), anchor = go.transform, uuid = ua.Uuid.ToString(),
                    size = new Vector2(Convert.ToSingle(r["w"]), Convert.ToSingle(r["d"])),
                });
            }
            Debug.Log($"[Jarvis] mats restored: {string.Join(", ", _mats.Select(m => m.name))}");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] mat restore failed: " + e.Message);
        }
    }

    // --- showing them ----------------------------------------------------------------------------

    /// Outline every mat for a few seconds ("show my mats").
    public void ShowAll(float seconds = 6f)
    {
        foreach (var m in _mats) Outline(m, seconds);
        OnStatus?.Invoke(_mats.Count == 0 ? "No mats set up yet -- say \"set up a mat\"." :
                         string.Join(", ", _mats.Select(m => m.name)));
    }

    void Outline(Mat m, float seconds)
    {
        if (m.anchor == null) return;
        var lr = Ui.Line(m.anchor, "outline", Ui.Accent, 0.003f, loop: true);
        lr.useWorldSpace = false;
        var hw = m.size.x * 0.5f;
        var hd = m.size.y * 0.5f;
        lr.positionCount = 4;
        lr.SetPositions(new[] { new Vector3(-hw, 0.002f, -hd), new Vector3(hw, 0.002f, -hd), new Vector3(hw, 0.002f, hd), new Vector3(-hw, 0.002f, hd) });
        var label = Ui.Label(m.anchor, m.name, new Vector3(-hw, 0.004f, -hd - 0.02f), 0.02f, Ui.Accent);
        label.transform.localRotation = Quaternion.Euler(90f, 0f, 0f);
        Destroy(lr.gameObject, seconds);
        Destroy(label.gameObject, seconds);
    }

    void BuildHud()
    {
        if (_hud == null)
        {
            _hud = new GameObject("MatSetupHud").transform;
            _hudText = Ui.Label(_hud, "", Vector3.zero, 0.02f, Ui.Accent, TextAnchor.MiddleCenter);
        }
        if (_marker == null)
        {
            var m = GameObject.CreatePrimitive(PrimitiveType.Sphere);
            Destroy(m.GetComponent<Collider>());
            Ui.SetColor(m.GetComponent<Renderer>(), Color.white);
            _marker = m.transform;
        }
    }

    void PlaceHud()
    {
        if (_hud == null || head == null) return;
        _hud.SetPositionAndRotation(head.position + head.forward * 0.9f + head.up * 0.18f, Quaternion.LookRotation(head.forward, head.up));
    }
}
