// The whole apartment as Jarvis's space (Jack, 2026-10-26: "walking over to my printers and hitting the
// wall ... I want a full apartment, walk around with my headset on taking care of things while Jarvis
// and I work").
//
// Two things:
//   * No Guardian boundary. Jarvis is passthrough the whole time -- he sees his real walls and furniture
//     -- and Meta lets a passthrough app hide the boundary (OVRProjectConfig.boundaryVisibilitySupport,
//     set in JarvisProjectSetup). The headset tracks across the apartment fine; the boundary was the
//     only thing stopping him at the edge of the room he'd drawn.
//   * Pins: named spots in the real world (spatial anchors, saved on the headset) where a feature lives
//     -- "printers" over his actual printers in the living room. Placed once by moving the thing there;
//     it comes back to the same spot every session. Same storage pattern as the desk and lamp pins.
//   * Rooms: "this is the living room" pins a room where he's standing ("room:<name>" pins). The room
//     he's in is the nearest room pin; with the pins he's standing by (within 2.5 m), it goes to Jarvis
//     whenever it changes (OnWhere), so a question asked in the headset is answered for where he is.
//     His printers are in the living room, so pinning them names the living room too if it isn't yet.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using UnityEngine;

public class RoomScale : MonoBehaviour
{
    public event Action<string> OnPinReady;
    /// (room, pins he's standing by) whenever either changes, and every minute regardless.
    public event Action<string, string[]> OnWhere;
    public Transform head;

    const string RoomPrefix = "room:";
    const float RoomReach = 9f, NearReach = 2.5f;
    string _room = "", _near = "";
    float _nextWhere, _whereSent;

    const string IndexKey = "jarvis_pins";
    readonly Dictionary<string, GameObject> _pins = new Dictionary<string, GameObject>();
    float _nextBoundaryLog;
    bool _boundaryReported;

    async void Start()
    {
        await RestoreAll();
    }

    void Update()
    {
        Where();
        // OVRManager re-applies this every frame once passthrough is up; keep asking for it.
        var m = OVRManager.instance;
        if (m == null) return;
        m.shouldBoundaryVisibilityBeSuppressed = true;
        if (Time.unscaledTime >= _nextBoundaryLog && (!_boundaryReported || !m.isBoundaryVisibilitySuppressed))
        {
            _nextBoundaryLog = Time.unscaledTime + 10f;
            _boundaryReported = m.isBoundaryVisibilitySuppressed;
            Debug.Log($"[Jarvis] boundary {(m.isBoundaryVisibilitySuppressed ? "hidden: walk anywhere" : "still showing (waiting for passthrough / system)")}");
        }
    }

    // --- rooms ------------------------------------------------------------------------------------

    /// Name the room he's standing in (a pin on the floor where he is).
    public void SetRoomHere(string name)
    {
        name = (name ?? "").Trim().ToLowerInvariant();
        if (name.Length == 0 || head == null) return;
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up);
        Pin(RoomPrefix + name, new Pose(head.position, flat.sqrMagnitude > 0.01f ? Quaternion.LookRotation(flat, Vector3.up) : Quaternion.identity));
        _room = "";                                   // report the change straight away
        _nextWhere = 0f;
    }

    public string CurrentRoom => _room;

    void Where()
    {
        if (head == null || Time.unscaledTime < _nextWhere) return;
        _nextWhere = Time.unscaledTime + 1f;
        string room = null;
        var best = float.MaxValue;
        var near = new List<string>();
        foreach (var kv in _pins)
        {
            if (kv.Value == null) continue;
            var d = Vector3.ProjectOnPlane(kv.Value.transform.position - head.position, Vector3.up).magnitude;
            if (kv.Key.StartsWith(RoomPrefix))
            {
                if (d < RoomReach && d < best)
                {
                    best = d;
                    room = kv.Key.Substring(RoomPrefix.Length);
                }
            }
            else if (d < NearReach) near.Add(kv.Key);
        }
        room ??= "";
        var nearKey = string.Join(",", near.OrderBy(n => n));
        if (room == _room && nearKey == _near && Time.unscaledTime - _whereSent < 60f) return;
        if (room != _room || nearKey != _near)
            Debug.Log($"[Jarvis] where: {(room.Length > 0 ? room : "an unnamed room")}{(near.Count > 0 ? ", by the " + nearKey : "")}");
        _room = room;
        _near = nearKey;
        _whereSent = Time.unscaledTime;
        OnWhere?.Invoke(room, near.ToArray());
    }

    // --- pins -------------------------------------------------------------------------------------

    /// Where this pin is now (anchors follow the headset's map as it refines), if it's been placed.
    public bool TryGet(string name, out Pose pose)
    {
        pose = default;
        if (!_pins.TryGetValue(name, out var go) || go == null) return false;
        pose = new Pose(go.transform.position, go.transform.rotation);
        return true;
    }

    public bool Has(string name) => _pins.TryGetValue(name, out var go) && go != null;

    /// Put this pin here (replacing where it was) and save it on the headset.
    public async void Pin(string name, Pose pose)
    {
        await Drop(name);
        var flat = Vector3.ProjectOnPlane(pose.rotation * Vector3.forward, Vector3.up);
        var go = new GameObject("Pin " + name);
        go.transform.SetPositionAndRotation(pose.position, flat.sqrMagnitude > 0.01f ? Quaternion.LookRotation(flat, Vector3.up) : pose.rotation);
        _pins[name] = go;
        var anchor = go.AddComponent<OVRSpatialAnchor>();
        try
        {
            if (!await anchor.WhenLocalizedAsync()) throw new Exception("anchor did not localize");
            var saved = await anchor.SaveAnchorAsync();
            if (!saved.Success) throw new Exception("save failed: " + saved.Status);
            PlayerPrefs.SetString(Key(name), anchor.Uuid.ToString());
            var names = Names();
            if (!names.Contains(name)) PlayerPrefs.SetString(IndexKey, string.Join(",", names.Append(name)));
            PlayerPrefs.Save();
            Debug.Log($"[Jarvis] pinned {name} at {pose.position:F2} (anchor {anchor.Uuid})");
            // He said his printers are in the living room: name it from them if no room is named yet.
            if (name == "printers" && !_pins.Keys.Any(k => k.StartsWith(RoomPrefix)))
                Pin(RoomPrefix + "living room", pose);
        }
        catch (Exception e)
        {
            Debug.LogWarning($"[Jarvis] pin {name} not saved: {e.Message}");
        }
    }

    public async void Forget(string name)
    {
        await Drop(name);
        PlayerPrefs.DeleteKey(Key(name));
        PlayerPrefs.SetString(IndexKey, string.Join(",", Names().Where(n => n != name)));
        PlayerPrefs.Save();
        Debug.Log($"[Jarvis] forgot the {name} pin");
    }

    static string Key(string name) => "jarvis_pin_" + name;

    static List<string> Names() =>
        PlayerPrefs.GetString(IndexKey, "").Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries).ToList();

    async Task Drop(string name)
    {
        if (!_pins.TryGetValue(name, out var go)) return;
        _pins.Remove(name);
        if (go == null) return;
        var anchor = go.GetComponent<OVRSpatialAnchor>();
        if (anchor != null && anchor.Created)
        {
            try { await anchor.EraseAnchorAsync(); }
            catch (Exception e) { Debug.LogWarning($"[Jarvis] erasing old {name} pin: {e.Message}"); }
        }
        Destroy(go);
    }

    async Task RestoreAll()
    {
        var byUuid = new Dictionary<Guid, string>();
        foreach (var n in Names())
            if (Guid.TryParse(PlayerPrefs.GetString(Key(n), ""), out var g)) byUuid[g] = n;
        if (byUuid.Count == 0) return;
        try
        {
            var unbound = new List<OVRSpatialAnchor.UnboundAnchor>();
            var result = await OVRSpatialAnchor.LoadUnboundAnchorsAsync(byUuid.Keys, unbound);
            if (!result.Success)
            {
                Debug.LogWarning("[Jarvis] pins not loaded: " + result.Status);
                return;
            }
            foreach (var ua in unbound)
            {
                if (!byUuid.TryGetValue(ua.Uuid, out var name)) continue;
                if (!ua.Localized && !await ua.LocalizeAsync())
                {
                    Debug.LogWarning($"[Jarvis] {name} pin would not localize (is he in another room?)");
                    continue;
                }
                var go = new GameObject("Pin " + name);
                ua.BindTo(go.AddComponent<OVRSpatialAnchor>());
                _pins[name] = go;
                Debug.Log($"[Jarvis] {name} pin restored at {go.transform.position:F2}");
                OnPinReady?.Invoke(name);
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] pin restore failed: " + e.Message);
        }
    }
}
