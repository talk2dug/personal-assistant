// Desk mode: a real table becomes Jarvis's desk, where the board and the orb live.
//
// "Jarvis, set my desk here"  -> the table you're at, from the Quest's room scan (MRUK); with
//                                no scanned table, the height of your hand if it's resting on
//                                one, else a desk-height surface in front of you.
// "Jarvis, draw my desk"      -> pinch one corner, drag to the opposite corner, let go.
// "Jarvis, forget my desk"    -> cleared.
//
// The desk is saved as a spatial anchor, so it's still there next time you put the headset on.
// Desk frame: origin = centre of the table top, +Y up, +Z away from you, +X to your right.
using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using Meta.XR.MRUtilityKit;
using UnityEngine;
using UnityEngine.Android;

public class DeskManager : MonoBehaviour
{
    public Transform head;
    public HandInput input;

    /// The desk changed: its transform (null when cleared) and size (width, depth) in metres.
    public event Action<Transform, Vector2> OnDeskChanged;
    /// Something worth saying in the caption ("Pinch one corner…").
    public event Action<string> OnStatus;

    public Transform Desk => _anchorGo != null ? _anchorGo.transform : null;
    public Vector2 Size { get; private set; } = new Vector2(1.2f, 0.6f);
    public bool Drawing => _drawing;

    const string UuidKey = "jarvis_desk_anchor";
    const string SizeKey = "jarvis_desk_size";
    static readonly Vector2 DefaultSize = new Vector2(1.2f, 0.6f);

    GameObject _anchorGo;
    LineRenderer _outline;
    float _outlineGlow;
    bool _drawing, _dragging;
    Vector3 _cornerA, _cornerB;
    Quaternion _drawYaw;
    LineRenderer _drawRect;

    void Awake()
    {
        _drawRect = Ui.Line(transform, "DrawRect", new Color(0.4f, 0.9f, 1f, 0.9f), 0.004f, loop: true);
        _drawRect.useWorldSpace = true;
    }

    async void Start()
    {
        input.OnPinchDown += PinchDown;
        input.OnPinchHeld += PinchHeld;
        input.OnPinchUp += PinchUp;
        await LoadRoom(askToScan: false);
        await Restore();
    }

    /// The room scan (tables, walls) from the headset. With askToScan, an unscanned room opens
    /// Meta's Space Setup -- only when he asks ("Jarvis, scan my room").
    public async Task LoadRoom(bool askToScan)
    {
        var mruk = MRUK.Instance;
        if (mruk == null) return;
        if (!Permission.HasUserAuthorizedPermission(OVRPermissionsRequester.ScenePermission))
        {
            Permission.RequestUserPermission(OVRPermissionsRequester.ScenePermission);
            return;
        }
        try
        {
            var result = await mruk.LoadSceneFromDevice(requestSceneCaptureIfNoDataFound: askToScan);
            var rooms = mruk.Rooms?.Count ?? 0;
            Debug.Log($"[Jarvis] room scan: {result}, {rooms} room(s)");
            if (askToScan)
                OnStatus?.Invoke(rooms > 0 ? "Room mapped. Say \"set my desk here\" at your table."
                                           : "No room scan yet.");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] room scan load failed: " + e.Message);
        }
    }

    public bool HasRoomScan => MRUK.Instance != null && (MRUK.Instance.Rooms?.Count ?? 0) > 0;

    // --- placing ---------------------------------------------------------------------------

    public void SetHere()
    {
        CancelDraw();
        var table = BestTable(out var center, out var forward, out var size);
        if (table)
        {
            Place(center, forward, size);
            OnStatus?.Invoke("Desk set on your table.");
            return;
        }
        var flatForward = Flat(head.forward);
        var height = head.position.y - 0.45f;                 // seated at a desk
        foreach (var hand in new[] { input.leftHand, input.rightHand })
        {
            // A hand resting on the table says exactly where it is.
            if (hand != null && hand.IsTracked && hand.IsDataHighConfidence && head.position.y - hand.transform.position.y > 0.25f)
                height = Mathf.Min(height, hand.transform.position.y - 0.02f);
        }
        var c = head.position + flatForward * 0.45f;
        c.y = height;
        Place(c, flatForward, DefaultSize);
        OnStatus?.Invoke(HasRoomScan
            ? "Desk set. Say \"draw my desk\" to trace it exactly."
            : "Desk set at hand height. Say \"scan my room\" once and I'll snap to the real table.");
    }

    public void BeginDraw()
    {
        // Pressing Draw desk again (or brushing it) while drawing cancels: drawing takes every pinch,
        // and on 2026-10-13 a stray press left him in it with nothing seeming to work.
        if (_drawing)
        {
            CancelDraw();
            OnStatus?.Invoke("Desk drawing cancelled.");
            return;
        }
        _drawing = true;
        _dragging = false;
        _drawStarted = Time.time;
        input.Capture = true;
        OnStatus?.Invoke("Drawing the desk: pinch one corner and drag to the opposite corner. (Say \"stop drawing\" to cancel.)");
    }

    float _drawStarted;
    const float DrawTimeout = 30f;

    void LateUpdate()
    {
        // Nobody started a stroke: give his hands back rather than leave every pinch captured.
        if (_drawing && !_dragging && Time.time - _drawStarted > DrawTimeout)
        {
            CancelDraw();
            OnStatus?.Invoke("Desk drawing timed out.");
        }
    }

    public void CancelDraw()
    {
        _drawing = _dragging = false;
        input.Capture = false;
        _drawRect.positionCount = 0;
    }

    public async void Clear()
    {
        CancelDraw();
        await DropAnchor();
        PlayerPrefs.DeleteKey(UuidKey);
        PlayerPrefs.DeleteKey(SizeKey);
        PlayerPrefs.Save();
        OnDeskChanged?.Invoke(null, Size);
        OnStatus?.Invoke("Desk cleared.");
    }

    void PinchDown(bool right, Vector3 p)
    {
        if (!_drawing) return;
        _dragging = true;
        _cornerA = _cornerB = p;
        _drawYaw = Quaternion.LookRotation(Flat(head.forward), Vector3.up);
    }

    void PinchHeld(bool right, Vector3 p)
    {
        if (!_drawing || !_dragging) return;
        _cornerB = p;
        DrawRect();
    }

    void PinchUp(bool right, Vector3 p)
    {
        if (!_drawing || !_dragging) return;
        _cornerB = p;
        var local = Quaternion.Inverse(_drawYaw) * (_cornerB - _cornerA);
        var size = new Vector2(Mathf.Abs(local.x), Mathf.Abs(local.z));
        if (size.x < 0.2f || size.y < 0.15f)
        {
            _dragging = false;
            _drawRect.positionCount = 0;
            OnStatus?.Invoke("That was small for a desk. Pinch a corner and drag to the opposite corner.");
            return;
        }
        var center = (_cornerA + _cornerB) * 0.5f;
        center.y = Mathf.Min(_cornerA.y, _cornerB.y) - 0.01f;      // fingertips sit just above the top
        CancelDraw();
        Place(center, _drawYaw * Vector3.forward, size);
        OnStatus?.Invoke("Desk drawn.");
    }

    void DrawRect()
    {
        var local = Quaternion.Inverse(_drawYaw) * (_cornerB - _cornerA);
        var y = Mathf.Min(_cornerA.y, _cornerB.y);
        var a = new Vector3(_cornerA.x, y, _cornerA.z);
        var right = _drawYaw * new Vector3(local.x, 0, 0);
        var fwd = _drawYaw * new Vector3(0, 0, local.z);
        _drawRect.positionCount = 4;
        _drawRect.SetPositions(new[] { a, a + right, a + right + fwd, a + fwd });
    }

    /// The scanned table nearest where you're facing, if the room has been scanned.
    bool BestTable(out Vector3 center, out Vector3 forward, out Vector2 size)
    {
        center = forward = default;
        size = DefaultSize;
        var mruk = MRUK.Instance;
        if (mruk == null || !mruk.IsInitialized) return false;
        var room = mruk.GetCurrentRoom();
        if (room == null) return false;
        var best = float.MaxValue;
        MRUKAnchor pick = null;
        foreach (var a in room.Anchors)
        {
            if (a == null || !a.HasAnyLabel(MRUKAnchor.SceneLabels.TABLE) || !a.PlaneRect.HasValue) continue;
            var to = a.transform.position - head.position;
            var dist = new Vector3(to.x, 0f, to.z).magnitude;
            if (dist > 3f) continue;
            var score = dist + Vector3.Angle(Flat(head.forward), Flat(to)) / 45f;
            if (score < best)
            {
                best = score;
                pick = a;
            }
        }
        if (pick == null) return false;
        var rect = pick.PlaneRect.Value;
        var t = pick.transform;
        center = t.TransformPoint(new Vector3(rect.center.x, rect.center.y, 0f));
        // The plane's in-surface axes; take whichever runs most nearly away from you as depth.
        var toward = Flat(center - head.position);
        var axes = new[] { (Flat(t.up), rect.height, rect.width), (Flat(t.right), rect.width, rect.height) };
        var chosen = axes[0];
        var bestDot = -1f;
        foreach (var axis in axes)
        {
            if (axis.Item1.sqrMagnitude < 0.01f) continue;
            var d = Mathf.Abs(Vector3.Dot(axis.Item1.normalized, toward.normalized));
            if (d > bestDot)
            {
                bestDot = d;
                chosen = axis;
            }
        }
        if (chosen.Item1.sqrMagnitude < 0.01f) return false;           // not a horizontal surface after all
        forward = chosen.Item1.normalized;
        if (Vector3.Dot(forward, toward) < 0) forward = -forward;
        size = new Vector2(Mathf.Max(0.3f, chosen.Item3), Mathf.Max(0.25f, chosen.Item2));
        return true;
    }

    // --- persistence -------------------------------------------------------------------------

    async void Place(Vector3 center, Vector3 forward, Vector2 size)
    {
        await DropAnchor();
        Size = size;
        _anchorGo = new GameObject("Desk");
        _anchorGo.transform.SetPositionAndRotation(center, Quaternion.LookRotation(Flat(forward), Vector3.up));
        BuildOutline();
        OnDeskChanged?.Invoke(_anchorGo.transform, Size);
        var anchor = _anchorGo.AddComponent<OVRSpatialAnchor>();
        try
        {
            if (!await anchor.WhenLocalizedAsync()) throw new Exception("anchor did not localize");
            var saved = await anchor.SaveAnchorAsync();
            if (!saved.Success) throw new Exception("save failed: " + saved.Status);
            PlayerPrefs.SetString(UuidKey, anchor.Uuid.ToString());
            PlayerPrefs.SetString(SizeKey, $"{size.x:F3},{size.y:F3}");
            PlayerPrefs.Save();
            Debug.Log($"[Jarvis] desk saved as anchor {anchor.Uuid} ({size.x:F2} x {size.y:F2} m)");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] desk anchor not saved: " + e.Message);
        }
    }

    async Task Restore()
    {
        var saved = PlayerPrefs.GetString(UuidKey, "");
        if (!Guid.TryParse(saved, out var uuid)) return;
        var parts = PlayerPrefs.GetString(SizeKey, "").Split(',');
        if (parts.Length == 2 && float.TryParse(parts[0], System.Globalization.NumberStyles.Float,
                System.Globalization.CultureInfo.InvariantCulture, out var w)
            && float.TryParse(parts[1], System.Globalization.NumberStyles.Float,
                System.Globalization.CultureInfo.InvariantCulture, out var d))
            Size = new Vector2(w, d);
        try
        {
            var unbound = new List<OVRSpatialAnchor.UnboundAnchor>();
            var result = await OVRSpatialAnchor.LoadUnboundAnchorsAsync(new[] { uuid }, unbound);
            if (!result.Success || unbound.Count == 0)
            {
                Debug.LogWarning("[Jarvis] saved desk anchor not found: " + result.Status);
                return;
            }
            var ua = unbound[0];
            if (!ua.Localized && !await ua.LocalizeAsync())
            {
                Debug.LogWarning("[Jarvis] saved desk anchor would not localize");
                return;
            }
            _anchorGo = new GameObject("Desk");
            var anchor = _anchorGo.AddComponent<OVRSpatialAnchor>();
            ua.BindTo(anchor);
            BuildOutline();
            Debug.Log("[Jarvis] desk restored from anchor " + uuid);
            OnDeskChanged?.Invoke(_anchorGo.transform, Size);
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] desk restore failed: " + e.Message);
        }
    }

    async Task DropAnchor()
    {
        if (_anchorGo == null) return;
        var anchor = _anchorGo.GetComponent<OVRSpatialAnchor>();
        if (anchor != null && anchor.Created)
        {
            try { await anchor.EraseAnchorAsync(); }
            catch (Exception e) { Debug.LogWarning("[Jarvis] erasing old desk anchor: " + e.Message); }
        }
        Destroy(_anchorGo);
        _anchorGo = null;
        _outline = null;
    }

    void BuildOutline()
    {
        _outline = Ui.Line(_anchorGo.transform, "DeskOutline", new Color(0.35f, 0.8f, 1f, 0.5f), 0.003f, loop: true);
        var hx = Size.x * 0.5f;
        var hz = Size.y * 0.5f;
        _outline.positionCount = 4;
        _outline.SetPositions(new[]
        {
            new Vector3(-hx, 0.003f, -hz), new Vector3(hx, 0.003f, -hz),
            new Vector3(hx, 0.003f, hz), new Vector3(-hx, 0.003f, hz),
        });
        _outlineGlow = 1f;
    }

    void Update()
    {
        if (_outline == null) return;
        // Bright when placed, then settles to a faint edge you can still see.
        _outlineGlow = Mathf.Max(0f, _outlineGlow - Time.deltaTime * 0.4f);
        var c = new Color(0.35f, 0.8f, 1f, 0.22f + _outlineGlow * 0.6f);
        _outline.startColor = _outline.endColor = c;
    }

    static Vector3 Flat(Vector3 v)
    {
        v.y = 0f;
        return v.sqrMagnitude > 1e-6f ? v.normalized : Vector3.forward;
    }
}
