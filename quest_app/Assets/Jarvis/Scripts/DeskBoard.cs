// Jarvis's UI, laid out on the desk like a set of monitors: Today in the middle, Needs You on
// the left, the crypto desk on the right, the team and the house angled in at the sides, and a
// control strip lying along the front edge. Without a desk it floats in front of you instead.
// Data comes from /api/headset/board (JarvisApp fetches it); this only draws it.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json.Linq;
using UnityEngine;

public class DeskBoard : MonoBehaviour
{
    public Transform head;

    // Wired by JarvisApp.
    public Action ToggleTalk, Look, DeskHere, DrawDesk, HideBoard, ToggleCanvas, ToggleDesktop, ToggleMedia;
    public Action<string> TalkAbout;                 // "let's deal with <need>"
    public Action<string> ToggleEntity;              // home tile entity_id
    public Action<string, string> ShowCard;          // title, body

    public bool Visible { get; private set; }
    public Vector3 OrbPark => _root != null ? _root.TransformPoint(_orbLocal) : Vector3.zero;
    public Vector3 CardSpot => _root != null ? _root.TransformPoint(_cardLocal) : Vector3.zero;
    public Vector3 CanvasSpot => _root != null ? _root.TransformPoint(_canvasLocal) : Vector3.zero;
    public Quaternion Facing => _root != null ? _root.rotation : Quaternion.identity;

    Transform _root;
    Transform _anchor;                               // the desk, when there is one
    Vector2 _size = new Vector2(1.2f, 0.6f);
    Vector3 _orbLocal, _cardLocal, _canvasLocal;
    readonly Dictionary<string, Transform> _content = new Dictionary<string, Transform>();
    TextMesh _clock;
    UiButton _talkButton;
    JObject _data;
    bool _talking;

    // --- placement ------------------------------------------------------------------------

    /// Put the board on a desk (or, with null, float it in front of him).
    public void Attach(Transform desk, Vector2 size)
    {
        _anchor = desk;
        _size = size;
        Build();
    }

    public void Show()
    {
        if (_root == null || (_anchor == null && !Visible)) Build();
        Visible = true;
        _root.gameObject.SetActive(true);
    }

    public void Hide()
    {
        Visible = false;
        if (_root != null) _root.gameObject.SetActive(false);
    }

    /// Development: square the board up to the headset's actual view (any orientation), so a
    /// screenshot of a headset sitting on a desk shows the UI.
    public void PlaceForView()
    {
        if (_root == null || _anchor != null) return;
        _root.position = head.position + head.forward * 1.05f - head.up * 0.22f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }

    /// Bring a floating board back in front of him (no effect on a desk board).
    public void Recall()
    {
        if (_anchor == null) Build();
    }

    void Build()
    {
        if (_root != null) Destroy(_root.gameObject);
        _content.Clear();
        _root = new GameObject("Board").transform;
        if (_anchor != null)
        {
            _root.SetParent(_anchor, false);
        }
        else
        {
            // Floating: a virtual desk surface a little below and in front of his eyes.
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.position = head.position + flat * 0.6f + Vector3.down * 0.5f;
            _root.rotation = Quaternion.LookRotation(flat, Vector3.up);
            _size = new Vector2(1.2f, 0.6f);
        }
        Visible = true;

        var d = _size.y;
        var backZ = Mathf.Max(0.12f, d * 0.5f - 0.06f);
        var user = new Vector3(0f, 0.45f, -d * 0.5f - 0.3f);
        _orbLocal = new Vector3(0f, 0.5f, backZ);
        // Where he put the orb himself, if he moved it off the default spot.
        var orbSaved = PlayerPrefs.GetString(OrbKey, "").Split(',');
        if (orbSaved.Length == 3 && float.TryParse(orbSaved[0], NumberStyles.Float, CultureInfo.InvariantCulture, out var ox)
            && float.TryParse(orbSaved[1], NumberStyles.Float, CultureInfo.InvariantCulture, out var oy)
            && float.TryParse(orbSaved[2], NumberStyles.Float, CultureInfo.InvariantCulture, out var oz))
            _orbLocal = new Vector3(ox, oy, oz);
        _cardLocal = new Vector3(0f, 0.27f, 0f);
        _canvasLocal = new Vector3(0f, 0.72f, backZ + 0.12f);       // above the monitors, like a wall frame

        Panel("today", "TODAY", new Vector3(0f, 0.2f, backZ), new Vector2(0.44f, 0.33f), user);
        Panel("needs", "NEEDS YOU", new Vector3(-0.47f, 0.2f, backZ - 0.07f), new Vector2(0.42f, 0.33f), user);
        Panel("crypto", "CRYPTO DESK", new Vector3(0.47f, 0.19f, backZ - 0.07f), new Vector2(0.42f, 0.3f), user);
        Panel("team", "THE TEAM", new Vector3(-0.83f, 0.22f, backZ - 0.36f), new Vector2(0.36f, 0.36f), user);
        Panel("home", "HOME", new Vector3(0.83f, 0.22f, backZ - 0.36f), new Vector2(0.36f, 0.38f), user);
        Dock(new Vector3(0f, 0.035f, -d * 0.5f + 0.1f));
        if (_data != null) Render(_data);
        else Placeholder();
    }

    Transform Panel(string key, string title, Vector3 pos, Vector2 size, Vector3 user)
    {
        var yaw = Mathf.Atan2(pos.x - user.x, pos.z - user.z) * Mathf.Rad2Deg;
        var p = Ui.Node(_root, key, pos, Quaternion.Euler(12f, yaw, 0f));
        var bg = Ui.Quad(p, "bg", Vector3.zero, size, Ui.Bg, order: 0);
        Movable(bg, p, key);
        Ui.Quad(p, "edge", new Vector3(0f, size.y * 0.5f - 0.002f, -0.0005f), new Vector2(size.x, 0.004f), Ui.Accent);
        Ui.Label(p, title, new Vector3(-size.x * 0.5f + 0.018f, size.y * 0.5f - 0.016f, 0f), 0.016f, Ui.Accent);
        var content = Ui.Node(p, "content", new Vector3(-size.x * 0.5f + 0.018f, size.y * 0.5f - 0.05f, -0.003f));
        content.gameObject.AddComponent<PanelSize>().Size = size;
        _content[key] = content;
        return p;
    }

    void Dock(Vector3 pos)
    {
        var p = Ui.Node(_root, "dock", pos, Quaternion.Euler(62f, 0f, 0f));
        var bg = Ui.Quad(p, "bg", Vector3.zero, new Vector2(0.93f, 0.085f), Ui.Bg, order: 0);
        Movable(bg, p, "dock");
        // The buttons cover the bar: a grip tab at its left end is what he grabs to move it.
        var grip = Ui.Handle(p, new Vector3(-0.93f * 0.5f - 0.026f, 0f, 0f), 0.085f);
        var g = Ui.MakeGrabbable(grip, p, "dock");
        g.OnPlanted += Save;
        var labels = new (string, Action)[]
        {
            ("Talk", () => ToggleTalk?.Invoke()),
            ("Look", () => Look?.Invoke()),
            ("Desk here", () => DeskHere?.Invoke()),
            ("Draw desk", () => DrawDesk?.Invoke()),
            ("Canvas", () => ToggleCanvas?.Invoke()),
            ("Desktop", () => ToggleDesktop?.Invoke()),
            ("Media", () => ToggleMedia?.Invoke()),
            ("Hide", () => HideBoard?.Invoke()),
        };
        var w = 0.102f;
        for (var i = 0; i < labels.Length; i++)
        {
            var x = (i - (labels.Length - 1) * 0.5f) * (w + 0.008f);
            var b = Ui.Button(p, labels[i].Item1, new Vector3(x, 0f, -0.002f), new Vector2(w, 0.06f), labels[i].Item2,
                              i == 0 ? Ui.AccentDim : Ui.BgLight, 0.018f);
            if (i == 0) _talkButton = b;
        }
        SetTalking(_talking);
    }

    // --- where he's planted things ------------------------------------------------------------
    // Saved relative to the board (and so to the desk), so a panel he moved stays put next time.

    const string PosePrefix = "jarvis_panel_";
    const string OrbKey = "jarvis_orb_spot";

    /// He moved the orb: that's its spot on the board from now on.
    public void SetOrbSpot(Vector3 world)
    {
        if (_root == null) return;
        _orbLocal = _root.InverseTransformPoint(world);
        PlayerPrefs.SetString(OrbKey, string.Format(CultureInfo.InvariantCulture, "{0:F4},{1:F4},{2:F4}", _orbLocal.x, _orbLocal.y, _orbLocal.z));
        PlayerPrefs.Save();
    }
    static readonly string[] Keys = { "today", "needs", "crypto", "team", "home", "dock" };

    void Movable(Renderer bg, Transform panel, string key)
    {
        var g = Ui.MakeGrabbable(bg, panel, key);
        g.OnPlanted += Save;
        var saved = PlayerPrefs.GetString(PosePrefix + key, "");
        var v = saved.Split(',');
        if (v.Length == 7)
        {
            var f = new float[7];
            for (var i = 0; i < 7; i++)
                float.TryParse(v[i], NumberStyles.Float, CultureInfo.InvariantCulture, out f[i]);
            panel.localPosition = new Vector3(f[0], f[1], f[2]);
            panel.localRotation = new Quaternion(f[3], f[4], f[5], f[6]);
        }
    }

    void Save(Grabbable g)
    {
        if (string.IsNullOrEmpty(g.key) || _root == null) return;
        var p = g.target;
        if (p.parent != _root) return;
        var lp = p.localPosition;
        var lr = p.localRotation;
        PlayerPrefs.SetString(PosePrefix + g.key, string.Join(",", new[] { lp.x, lp.y, lp.z, lr.x, lr.y, lr.z, lr.w }
            .Select(x => x.ToString("R", CultureInfo.InvariantCulture))));
        PlayerPrefs.Save();
    }

    /// Put every panel back where it started.
    public void ResetLayout()
    {
        foreach (var k in Keys) PlayerPrefs.DeleteKey(PosePrefix + k);
        PlayerPrefs.DeleteKey(OrbKey);
        PlayerPrefs.Save();
        if (_root != null) Build();
    }

    public void SetTalking(bool talking)
    {
        _talking = talking;
        if (_talkButton == null) return;
        _talkButton.SetLabel(talking ? "Stop" : "Talk");
        _talkButton.SetColor(talking ? new Color(0.6f, 0.2f, 0.2f, 0.95f) : Ui.AccentDim);
    }

    // --- content --------------------------------------------------------------------------

    void Placeholder()
    {
        foreach (var c in _content.Values)
            Ui.Label(c, "Loading from Jarvis…", Vector3.zero, 0.013f, Ui.Dim);
    }

    public void Render(JObject data)
    {
        _data = data;
        if (_root == null) return;
        Clear("today");
        Today(_content["today"], data);
        Clear("needs");
        Needs(_content["needs"], data["needs"] as JArray);
        Clear("crypto");
        Crypto(_content["crypto"], data["crypto"] as JObject);
        Clear("team");
        Team(_content["team"], data["agents"] as JArray);
        Clear("home");
        Home(_content["home"], data["home"] as JArray);
    }

    void Clear(string key)
    {
        var c = _content[key];
        for (var i = c.childCount - 1; i >= 0; i--) Destroy(c.GetChild(i).gameObject);
    }

    static Vector2 SizeOf(Transform content) => content.GetComponent<PanelSize>().Size;

    void Today(Transform c, JObject data)
    {
        var size = SizeOf(c);
        var innerW = size.x - 0.036f;
        _clock = Ui.Label(c, "", new Vector3(innerW, 0.036f, 0f), 0.03f, Ui.Text, TextAnchor.UpperRight, "clock");
        UpdateClock();
        var info = data["info"] as JObject;
        var y = 0f;
        var w = info?["weather"] as JObject;
        var line = DateTime.Now.ToString("ddd, MMM d", CultureInfo.InvariantCulture);
        if (w != null) line += $"   {(string)w["temp"]}{(string)w["unit"]} {(string)w["condition"]}";
        Ui.Label(c, line, new Vector3(0f, y, 0f), 0.0135f, Ui.Dim);
        y -= 0.024f;
        var next = info?["next"] as JObject;
        if (next != null)
        {
            Ui.Label(c, $"<color={Ui.Hex(Ui.Accent)}>Next</color>  {Ui.Clip((string)next["title"], 34)}  <color={Ui.Hex(Ui.Dim)}>{(string)next["when"]}</color>",
                     new Vector3(0f, y, 0f), 0.0135f, Ui.Text);
            y -= 0.028f;
        }
        var agenda = data["agenda"] as JArray ?? new JArray();
        var today = DateTime.Now.ToString("yyyy-MM-dd");
        var shown = 0;
        foreach (var e in agenda)
        {
            if (shown >= 7) break;
            var kind = (string)e["kind"] ?? "";
            var time = (string)e["time"];
            var tag = !string.IsNullOrEmpty(time) ? time : kind.ToUpperInvariant();
            if ((string)e["date"] != today) tag = "Tmrw " + tag;
            var color = kind == "bill" ? Ui.Amber : (bool?)e["urgent"] == true ? Ui.Red : Ui.Dim;
            Ui.Label(c, $"<color={Ui.Hex(color)}>{Ui.Clip(tag, 12),-12}</color> {Ui.Clip((string)e["title"], 38)}",
                     new Vector3(0f, y, 0f), 0.0125f, Ui.Text);
            y -= 0.021f;
            shown++;
        }
        if (shown == 0) Ui.Label(c, "Nothing else today.", new Vector3(0f, y, 0f), 0.0125f, Ui.Dim);

        // Readouts along the bottom edge.
        var readouts = data["readouts"] as JArray ?? new JArray();
        var tileW = (innerW - 0.012f) / 4f;
        for (var i = 0; i < Mathf.Min(4, readouts.Count); i++)
        {
            var r = readouts[i];
            var k = (string)r["k"];
            var col = k == "warn" ? Ui.Amber : k == "ok" ? Ui.Green : k == "dim" ? Ui.Dim : Ui.Text;
            var x = i * (tileW + 0.004f);
            var by = -(size.y - 0.05f) + 0.055f;
            Ui.Quad(c, "tile", new Vector3(x + tileW * 0.5f, by - 0.02f, 0.0005f), new Vector2(tileW, 0.05f), Ui.BgLight);
            Ui.Label(c, (string)r["value"], new Vector3(x + 0.008f, by, 0f), 0.019f, col);
            Ui.Label(c, Ui.Clip((string)r["label"], 16), new Vector3(x + 0.008f, by - 0.026f, 0f), 0.0095f, Ui.Dim);
        }
    }

    void UpdateClock()
    {
        if (_clock != null) _clock.text = DateTime.Now.ToString("h:mm tt", CultureInfo.InvariantCulture);
    }

    void Needs(Transform c, JArray needs)
    {
        var size = SizeOf(c);
        needs ??= new JArray();
        if (needs.Count == 0)
        {
            Ui.Label(c, "Nothing's waiting on you.", Vector3.zero, 0.013f, Ui.Dim);
            return;
        }
        const int cols = 3, rows = 2;
        var noteW = (size.x - 0.036f - 0.016f) / cols;
        var noteH = 0.115f;
        for (var i = 0; i < Mathf.Min(cols * rows, needs.Count); i++)
        {
            var n = needs[i];
            var col = i % cols;
            var row = i / cols;
            var pos = new Vector3(col * (noteW + 0.008f) + noteW * 0.5f, -row * (noteH + 0.01f) - noteH * 0.5f, 0f);
            var title = (string)n["title"] ?? "";
            var why = (string)n["why"] ?? "";
            var from = (string)n["from"] ?? "";
            var note = Ui.Button(c, "", pos, new Vector2(noteW, noteH),
                                 () => ShowCard?.Invoke(title, (string.IsNullOrEmpty(from) ? "" : $"From: {from}\n\n") + why),
                                 Ui.Sticky);
            Ui.Label(c, Ui.Wrap(title, 17, 5), pos + new Vector3(-noteW * 0.5f + 0.008f, noteH * 0.5f - 0.008f, -0.002f),
                     0.0105f, Ui.StickyText);
        }
        if (needs.Count > cols * rows)
            Ui.Label(c, $"+{needs.Count - cols * rows} more on the board", new Vector3(0f, -2 * (noteH + 0.01f) - 0.004f, 0f),
                     0.011f, Ui.Dim);
    }

    void Crypto(Transform c, JObject crypto)
    {
        var size = SizeOf(c);
        if (crypto == null)
        {
            Ui.Label(c, "No desk data.", Vector3.zero, 0.013f, Ui.Dim);
            return;
        }
        var equity = (double?)crypto["equity"] ?? 0;
        var ret = (double?)crypto["return_pct"] ?? 0;
        Ui.Label(c, equity.ToString("$#,##0.00", CultureInfo.InvariantCulture), Vector3.zero, 0.03f, Ui.Text);
        Ui.Label(c, (ret >= 0 ? "+" : "") + ret.ToString("0.00", CultureInfo.InvariantCulture) + "%",
                 new Vector3(size.x - 0.036f, 0f, 0f), 0.02f, ret >= 0 ? Ui.Green : Ui.Red, TextAnchor.UpperRight);
        var chartW = size.x - 0.036f;
        const float chartH = 0.1f;
        var top = -0.05f;
        Ui.Quad(c, "chart", new Vector3(chartW * 0.5f, top - chartH * 0.5f, 0.0005f), new Vector2(chartW, chartH), Ui.BgLight);
        var curve = ToList(crypto["curve"] as JArray);
        var hold = ToList(crypto["hold"] as JArray);
        var all = new List<float>(curve);
        all.AddRange(hold);
        if (all.Count > 1)
        {
            var min = Mathf.Min(all.ToArray());
            var max = Mathf.Max(all.ToArray());
            if (max - min < 1e-3f) max = min + 1f;
            Spark(c, "btc", hold, min, max, chartW, chartH, top, new Color(0.6f, 0.65f, 0.7f, 0.8f));
            Spark(c, "desk", curve, min, max, chartW, chartH, top, Ui.Accent);
        }
        Ui.Label(c, $"<color={Ui.Hex(Ui.Accent)}>desk</color>  vs  <color=#9aa4ad>holding BTC</color>",
                 new Vector3(0f, top - chartH - 0.008f, 0f), 0.0105f, Ui.Dim);
        var y = top - chartH - 0.032f;
        foreach (var p in crypto["positions"] as JArray ?? new JArray())
        {
            var pct = (double?)p["pct"] ?? 0;
            Ui.Label(c, $"{(string)p["code"],-6} <color={Ui.Hex(pct >= 0 ? Ui.Green : Ui.Red)}>{(pct >= 0 ? "+" : "")}{pct:0.00}%</color>",
                     new Vector3(0f, y, 0f), 0.012f, Ui.Text);
            y -= 0.018f;
        }
        var win = (double?)crypto["win_rate_pct"];
        if (win != null)
            Ui.Label(c, $"win rate {win:0.#}%", new Vector3(size.x - 0.036f, top - chartH - 0.032f, 0f), 0.0115f, Ui.Dim,
                     TextAnchor.UpperRight);
    }

    static List<float> ToList(JArray a)
    {
        var l = new List<float>();
        if (a == null) return l;
        foreach (var v in a) l.Add((float)v);
        return l;
    }

    static void Spark(Transform c, string name, List<float> values, float min, float max, float w, float h, float top, Color color)
    {
        if (values.Count < 2) return;
        var lr = Ui.Line(c, name, color, 0.0025f);
        lr.positionCount = values.Count;
        for (var i = 0; i < values.Count; i++)
        {
            var x = w * i / (values.Count - 1);
            var y = top - h + h * (values[i] - min) / (max - min) * 0.9f + h * 0.05f;
            lr.SetPosition(i, new Vector3(x, y, -0.001f));
        }
    }

    void Team(Transform c, JArray agents)
    {
        agents ??= new JArray();
        var y = 0f;
        var shown = 0;
        foreach (var a in agents)
        {
            if (shown >= 10) break;
            var status = ((string)a["status"] ?? "").ToLowerInvariant();
            var ok = (bool?)a["ok"] ?? true;
            var color = !ok ? Ui.Red : status == "working" || status == "running" || status == "busy" ? Ui.Green : Ui.Dim;
            Ui.Quad(c, "dot", new Vector3(0.005f, y - 0.008f, 0f), new Vector2(0.008f, 0.008f), color);
            Ui.Label(c, Ui.Clip((string)a["name"], 22), new Vector3(0.016f, y, 0f), 0.0125f, Ui.Text);
            Ui.Label(c, Ui.Clip((string)a["detail"], 44), new Vector3(0.016f, y - 0.016f, 0f), 0.0095f, Ui.Dim);
            y -= 0.03f;
            shown++;
        }
        if (shown == 0) Ui.Label(c, "No agents reporting.", Vector3.zero, 0.013f, Ui.Dim);
    }

    void Home(Transform c, JArray rooms)
    {
        var size = SizeOf(c);
        rooms ??= new JArray();
        var y = 0f;
        var shown = 0;
        var innerW = size.x - 0.036f;
        foreach (var room in rooms)
        {
            var tiles = room["tiles"] as JArray ?? new JArray();
            if (tiles.Count == 0) continue;
            if (shown >= 6) break;
            Ui.Label(c, (string)room["name"], new Vector3(0f, y, 0f), 0.012f, Ui.Dim);
            y -= 0.017f;
            var bw = (innerW - 0.012f) / 3f;
            for (var i = 0; i < Mathf.Min(3, tiles.Count); i++)
            {
                var t = tiles[i];
                var id = (string)t["entity_id"];
                var on = (bool?)t["on"] ?? false;
                UiButton b = null;
                b = Ui.Button(c, Ui.Clip(ShortName((string)t["name"], (string)room["name"]), 13),
                              new Vector3(i * (bw + 0.006f) + bw * 0.5f, y - 0.014f, 0f), new Vector2(bw, 0.028f),
                              () =>
                              {
                                  on = !on;
                                  b.SetColor(on ? new Color(0.22f, 0.55f, 0.3f, 0.95f) : Ui.BgLight);
                                  ToggleEntity?.Invoke(id);
                              },
                              on ? new Color(0.22f, 0.55f, 0.3f, 0.95f) : Ui.BgLight, 0.011f);
            }
            y -= 0.036f;
            shown++;
        }
        if (shown == 0) Ui.Label(c, "Home Assistant isn't answering.", Vector3.zero, 0.012f, Ui.Dim);
    }

    static string ShortName(string name, string room)
    {
        name ??= "";
        if (!string.IsNullOrEmpty(room) && name.StartsWith(room + " ", StringComparison.OrdinalIgnoreCase))
            name = name.Substring(room.Length + 1);
        return name;
    }

    void Update()
    {
        if (Visible && Time.frameCount % 60 == 0) UpdateClock();
    }
}

/// Remembers a panel's size for laying out its content.
public class PanelSize : MonoBehaviour
{
    public Vector2 Size;
}
