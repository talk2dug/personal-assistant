// Light switches pinned at the real lamps: pick a light, carry its pin over to the lamp, let go.
// From then on the pin floats by that lamp -- across sessions, it's a spatial anchor like the desk --
// lit when the light is on; pinch it to switch the light. "Pin my lights" (or Lights on the wrist
// menu) opens the picker, where each light can be pinned or unpinned. Grab a pin to move it again.
using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

public class LampPins : MonoBehaviour
{
    public Transform head;
    public Action<string> Toggle;                   // entity id -> switch it (JarvisApp.HomeToggle)

    const string Key = "jarvis_lamp_pins";          // [{uuid, entity, name}]

    class Saved
    {
        public string uuid, entity, name;
    }

    class Pin
    {
        public string Entity, Name;
        public Transform Root;
        public UiButton Button;
        public OVRSpatialAnchor Anchor;
        public string Uuid;
    }

    readonly List<Pin> _pins = new List<Pin>();
    readonly Dictionary<string, (bool on, bool available, string name, string room)> _lights =
        new Dictionary<string, (bool, bool, string, string)>();
    Transform _picker;

    /// The board's data is only fetched while something needs it.
    public bool NeedsHome => _pins.Count > 0 || _picker != null;

    async void Start() => await Restore();

    /// Light states from the board's data (JarvisApp.FetchBoard).
    public void SetHome(JArray rooms)
    {
        if (rooms == null) return;
        _lights.Clear();
        foreach (var room in rooms)
            foreach (var t in room["tiles"] as JArray ?? new JArray())
            {
                var domain = (string)t["domain"];
                if (domain != "light" && domain != "switch") continue;
                _lights[(string)t["entity_id"]] = ((bool?)t["on"] == true, (bool?)t["available"] != false,
                                                   (string)t["name"], (string)room["name"]);
            }
        foreach (var p in _pins) Paint(p);
        if (_picker != null) BuildPicker();
    }

    // --- the picker ---------------------------------------------------------------------------

    public void ShowPicker()
    {
        if (_picker != null)
        {
            ClosePicker();
            return;
        }
        BuildPicker();
    }

    void ClosePicker()
    {
        if (_picker != null) Destroy(_picker.gameObject);
        _picker = null;
    }

    void BuildPicker()
    {
        var at = _picker != null ? new Pose(_picker.position, _picker.rotation) : InFront(0.75f, -0.1f);
        ClosePicker();
        _picker = new GameObject("LampPicker").transform;
        _picker.SetPositionAndRotation(at.position, at.rotation);
        const float w = 0.62f;
        var rows = Mathf.Max(1, Mathf.Min(14, _lights.Count));
        var h = 0.09f + ((rows + 1) / 2) * 0.05f;
        var bg = Ui.Quad(_picker, "bg", Vector3.zero, new Vector2(w, h), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bg, _picker);
        Ui.Label(_picker, "Pin a light by its lamp", new Vector3(-w * 0.5f + 0.02f, h * 0.5f - 0.015f, -0.003f), 0.017f, Ui.Accent);
        Ui.Button(_picker, "×", new Vector3(w * 0.5f - 0.025f, h * 0.5f - 0.025f, -0.003f), new Vector2(0.034f, 0.034f), ClosePicker, Ui.BgLight, 0.026f);
        if (_lights.Count == 0)
        {
            Ui.Label(_picker, "Getting your lights from Jarvis…", new Vector3(-w * 0.5f + 0.02f, h * 0.5f - 0.06f, -0.003f), 0.014f, Ui.Dim);
            return;
        }
        var i = 0;
        foreach (var kv in _lights)
        {
            if (i >= 14) break;
            var entity = kv.Key;
            var (on, _, name, room) = kv.Value;
            var pinned = _pins.Exists(p => p.Entity == entity);
            var x = -w * 0.5f + 0.02f + (i % 2) * (w * 0.5f);
            var y = h * 0.5f - 0.075f - (i / 2) * 0.05f;
            // Clip each part on its own: clipping the whole string cut the colour tag in half.
            Ui.Label(_picker, $"{Ui.Clip(name, 17)}\n<color={Ui.Hex(Ui.Dim)}>{Ui.Clip(room, 20)}</color>",
                     new Vector3(x, y + 0.017f, -0.003f), 0.012f, on ? Ui.Amber : Ui.Text);
            Ui.Button(_picker, pinned ? "Unpin" : "Pin", new Vector3(x + w * 0.5f - 0.055f, y, -0.003f), new Vector2(0.07f, 0.034f), () =>
            {
                if (pinned) _ = Remove(entity);
                else Add(entity, name);
                BuildPicker();
            }, pinned ? Ui.BgLight : Ui.AccentDim, 0.015f);
            i++;
        }
    }

    Pose InFront(float distance, float drop)
    {
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
        if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
        var pos = head.position + flat * distance + Vector3.up * drop;
        return new Pose(pos, Quaternion.LookRotation(flat, Vector3.up));
    }

    // --- pins ---------------------------------------------------------------------------------

    void Add(string entity, string name)
    {
        var pin = Spawn(entity, name, InFront(0.55f, 0.05f));
        _pins.Add(pin);
        Debug.Log("[Jarvis] lamp pin added; carry it to the lamp and let go");
    }

    Pin Spawn(string entity, string name, Pose pose)
    {
        var pin = new Pin { Entity = entity, Name = name };
        pin.Root = new GameObject("LampPin").transform;
        pin.Root.SetPositionAndRotation(pose.position, pose.rotation);
        // The handle (grab it to move the pin) and the switch above it.
        var handle = Ui.Quad(pin.Root, "handle", new Vector3(0f, -0.032f, 0.002f), new Vector2(0.11f, 0.02f), Ui.Bg, order: 0);
        var grab = Ui.MakeGrabbable(handle, pin.Root);
        grab.OnGrabbed += _ => Unanchor(pin);
        grab.OnPlanted += g => { var saving = Anchor(pin); };
        pin.Button = Ui.Button(pin.Root, Ui.Clip(name, 14), Vector3.zero, new Vector2(0.11f, 0.045f), () => Toggle?.Invoke(entity), Ui.BgLight, 0.014f);
        Paint(pin);
        return pin;
    }

    void Paint(Pin pin)
    {
        if (pin.Button == null) return;
        if (_lights.TryGetValue(pin.Entity, out var s))
            pin.Button.SetColor(!s.available ? new Color(0.2f, 0.2f, 0.2f, 0.8f) : s.on ? new Color(0.75f, 0.55f, 0.15f, 0.95f) : Ui.BgLight);
    }

    void LateUpdate()
    {
        // Pins turn to face him wherever he stands.
        foreach (var p in _pins)
            if (p.Root != null && p.Anchor == null)
                p.Root.rotation = Quaternion.LookRotation(Vector3.ProjectOnPlane(p.Root.position - head.position, Vector3.up), Vector3.up);
    }

    void Unanchor(Pin pin)
    {
        if (pin.Anchor == null) return;
        var old = pin.Anchor;
        pin.Anchor = null;
        _ = Erase(old);
    }

    static async Task Erase(OVRSpatialAnchor anchor)
    {
        try { if (anchor.Created) await anchor.EraseAnchorAsync(); }
        catch (Exception e) { Debug.LogWarning("[Jarvis] lamp pin erase: " + e.Message); }
        if (anchor != null) Destroy(anchor);
    }

    async Task Anchor(Pin pin)
    {
        // The anchor holds the pin where it was let go, upright and facing back the way he was.
        pin.Root.rotation = Quaternion.LookRotation(Vector3.ProjectOnPlane(pin.Root.position - head.position, Vector3.up), Vector3.up);
        var anchor = pin.Root.gameObject.AddComponent<OVRSpatialAnchor>();
        pin.Anchor = anchor;
        try
        {
            if (!await anchor.WhenLocalizedAsync()) throw new Exception("did not localize");
            var saved = await anchor.SaveAnchorAsync();
            if (!saved.Success) throw new Exception("save failed: " + saved.Status);
            pin.Uuid = anchor.Uuid.ToString();
            Persist();
            Debug.Log("[Jarvis] lamp pin anchored");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] lamp pin not anchored: " + e.Message);
        }
    }

    async Task Remove(string entity)
    {
        var pin = _pins.Find(p => p.Entity == entity);
        if (pin == null) return;
        _pins.Remove(pin);
        if (pin.Anchor != null)
        {
            try { if (pin.Anchor.Created) await pin.Anchor.EraseAnchorAsync(); }
            catch (Exception e) { Debug.LogWarning("[Jarvis] lamp pin erase: " + e.Message); }
        }
        if (pin.Root != null) Destroy(pin.Root.gameObject);
        Persist();
    }

    void Persist()
    {
        var list = new List<Saved>();
        foreach (var p in _pins)
            if (!string.IsNullOrEmpty(p.Uuid)) list.Add(new Saved { uuid = p.Uuid, entity = p.Entity, name = p.Name });
        PlayerPrefs.SetString(Key, JsonConvert.SerializeObject(list));
        PlayerPrefs.Save();
    }

    async Task Restore()
    {
        List<Saved> saved;
        try { saved = JsonConvert.DeserializeObject<List<Saved>>(PlayerPrefs.GetString(Key, "[]")) ?? new List<Saved>(); }
        catch (Exception) { saved = new List<Saved>(); }
        var uuids = new List<Guid>();
        foreach (var s in saved)
            if (Guid.TryParse(s.uuid, out var g)) uuids.Add(g);
        if (uuids.Count == 0) return;
        try
        {
            var unbound = new List<OVRSpatialAnchor.UnboundAnchor>();
            var result = await OVRSpatialAnchor.LoadUnboundAnchorsAsync(uuids, unbound);
            if (!result.Success) throw new Exception(result.Status.ToString());
            foreach (var ua in unbound)
            {
                var s = saved.Find(x => x.uuid == ua.Uuid.ToString());
                if (s == null) continue;
                if (!ua.Localized && !await ua.LocalizeAsync()) continue;
                var pin = Spawn(s.entity, s.name, new Pose(Vector3.zero, Quaternion.identity));
                pin.Uuid = s.uuid;
                pin.Anchor = pin.Root.gameObject.AddComponent<OVRSpatialAnchor>();
                ua.BindTo(pin.Anchor);
                _pins.Add(pin);
            }
            Debug.Log($"[Jarvis] lamp pins restored: {_pins.Count} of {saved.Count}");
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] lamp pins restore failed: " + e.Message);
        }
    }
}
