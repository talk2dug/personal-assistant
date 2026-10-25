// The day as a wall timeline: a long strip to hang on a wall -- the day's hours left to right, timed
// entries as blocks at their hour (stacked when they overlap), a red line at "now", and everything
// without a time (bills, tasks, reminders) in an all-day lane underneath. ‹ › for other days.
// "Show my day" / "hide my day", or the wrist menu. Data: /api/headset/day (routes/headset.py).
using System;
using System.Collections;
using System.Collections.Generic;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class DayWall : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;

    public bool Visible => _root != null;

    const float W = 1.5f, H = 0.44f, Pad = 0.04f;
    const float TrackTop = H * 0.5f - 0.1f, TrackBottom = -H * 0.5f + 0.13f;

    Transform _root, _content, _nowLine;
    TextMesh _label;
    Pose? _planted;
    DateTime _date = DateTime.Today;
    int _firstHour = 7, _lastHour = 23;
    float _nextRefresh, _nextNow;
    int? _nowMinutes;
    float _nowFetchedAt;

    public void Show()
    {
        _date = DateTime.Today;
        if (!Visible) Build();
        StartCoroutine(Load());
    }

    public void Hide()
    {
        if (_root == null) return;
        _planted = new Pose(_root.position, _root.rotation);
        Destroy(_root.gameObject);
        _root = null;
    }

    void Build()
    {
        _root = new GameObject("DayWall").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.SetPositionAndRotation(head.position + flat * 1.5f + Vector3.up * 0.15f, Quaternion.LookRotation(flat, Vector3.up));
        }
        var bg = Ui.Quad(_root, "bg", Vector3.zero, new Vector2(W, H), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bg, _root).OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);
        Ui.Quad(_root, "edge", new Vector3(0f, H * 0.5f - 0.002f, -0.0005f), new Vector2(W, 0.004f), Ui.Accent);
        _label = Ui.Label(_root, "Loading your day…", new Vector3(-W * 0.5f + Pad, H * 0.5f - 0.02f, -0.003f), 0.024f, Ui.Text);
        var y = H * 0.5f - 0.035f;
        Ui.Button(_root, "‹", new Vector3(W * 0.5f - 0.27f, y, -0.003f), new Vector2(0.045f, 0.04f), () => Go(-1), Ui.BgLight, 0.028f);
        Ui.Button(_root, "Today", new Vector3(W * 0.5f - 0.19f, y, -0.003f), new Vector2(0.09f, 0.04f), () => Go(0), Ui.BgLight, 0.018f);
        Ui.Button(_root, "›", new Vector3(W * 0.5f - 0.11f, y, -0.003f), new Vector2(0.045f, 0.04f), () => Go(1), Ui.BgLight, 0.028f);
        Ui.Button(_root, "×", new Vector3(W * 0.5f - 0.04f, y, -0.003f), new Vector2(0.045f, 0.04f), Hide, Ui.BgLight, 0.026f);
        _content = Ui.Node(_root, "content", new Vector3(0f, 0f, -0.002f));
    }

    void Go(int days)
    {
        _date = days == 0 ? DateTime.Today : _date.AddDays(days);
        StartCoroutine(Load());
    }

    IEnumerator Load()
    {
        var req = UnityWebRequest.Get(Http() + "/api/headset/day?date=" + _date.ToString("yyyy-MM-dd"));
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 30;
        yield return req.SendWebRequest();
        if (_root == null) yield break;
        _nextRefresh = Time.unscaledTime + 300f;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _label.text = "Couldn't reach Jarvis for your day.";
            yield break;
        }
        Draw(JObject.Parse(req.downloadHandler.text));
    }

    float X(float minutes)
    {
        var span = (_lastHour - _firstHour) * 60f;
        return -W * 0.5f + Pad + (W - 2 * Pad) * Mathf.Clamp01((minutes - _firstHour * 60f) / span);
    }

    void Draw(JObject day)
    {
        for (var i = _content.childCount - 1; i >= 0; i--) Destroy(_content.GetChild(i).gameObject);
        _nowLine = null;
        _label.text = (string)day["label"];
        var timed = day["timed"] as JArray ?? new JArray();
        var allday = day["allday"] as JArray ?? new JArray();

        // The hours: 7 am to 11 pm unless the day runs earlier or later.
        _firstHour = 7;
        _lastHour = 23;
        foreach (var t in timed)
        {
            _firstHour = Mathf.Min(_firstHour, (int)t["start"] / 60);
            _lastHour = Mathf.Max(_lastHour, Mathf.CeilToInt((int)t["end"] / 60f));
        }
        _lastHour = Mathf.Min(_lastHour, 24);
        for (var h = _firstHour; h <= _lastHour; h++)
        {
            var x = X(h * 60);
            Ui.Quad(_content, "hour", new Vector3(x, (TrackTop + TrackBottom) * 0.5f, 0f),
                    new Vector2(0.0015f, TrackTop - TrackBottom), new Color(1f, 1f, 1f, 0.08f));
            if (h < _lastHour)
            {
                var name = h == 0 || h == 24 ? "12a" : h < 12 ? $"{h}a" : h == 12 ? "12p" : $"{h - 12}p";
                Ui.Label(_content, name, new Vector3(x + 0.004f, TrackTop + 0.02f, 0f), 0.013f, Ui.Dim);
            }
        }

        // Timed entries, stacked into lanes when they overlap.
        var laneEnds = new List<float>();
        const int maxLanes = 3;
        var laneH = (TrackTop - TrackBottom - 0.01f) / maxLanes;
        foreach (var t in timed)
        {
            float start = (int)t["start"], end = (int)t["end"];
            var lane = laneEnds.FindIndex(e => e <= start);
            if (lane < 0)
            {
                if (laneEnds.Count >= maxLanes) lane = maxLanes - 1;
                else
                {
                    laneEnds.Add(0f);
                    lane = laneEnds.Count - 1;
                }
            }
            laneEnds[lane] = end;
            var x0 = X(start);
            var x1 = Mathf.Max(X(end), x0 + 0.03f);
            var y = TrackTop - 0.005f - laneH * (lane + 0.5f);
            var kind = (string)t["kind"];
            var color = (bool)t["urgent"] ? new Color(0.55f, 0.16f, 0.14f, 0.95f)
                      : kind == "reminder" ? new Color(0.45f, 0.32f, 0.08f, 0.95f) : Ui.AccentDim;
            Ui.Quad(_content, "block", new Vector3((x0 + x1) * 0.5f, y, -0.0005f), new Vector2(x1 - x0 - 0.003f, laneH - 0.006f), color);
            var hh = (int)start / 60;
            var mm = (int)start % 60;
            var when = (hh % 12 == 0 ? 12 : hh % 12) + (mm > 0 ? $":{mm:00}" : "") + (hh < 12 ? "a" : "p");
            var chars = Mathf.Max(4, Mathf.FloorToInt((x1 - x0) / 0.0085f));
            var where = (string)t["where"];
            var text = Ui.Clip($"{when} {(string)t["title"]}", chars);
            if (!string.IsNullOrEmpty(where) && laneH > 0.07f) text += "\n" + Ui.Clip(where, chars);
            Ui.Label(_content, text, new Vector3(x0 + 0.006f, y + laneH * 0.5f - 0.01f, -0.001f), 0.014f,
                     (bool)t["done"] ? Ui.Dim : Ui.Text);
        }
        if (timed.Count == 0)
            Ui.Label(_content, "Nothing at a set time.", new Vector3(-W * 0.5f + Pad, (TrackTop + TrackBottom) * 0.5f + 0.01f, 0f), 0.016f, Ui.Dim);

        // All day: bills, tasks, reminders without a time.
        var ay = -H * 0.5f + 0.065f;
        Ui.Label(_content, "All day", new Vector3(-W * 0.5f + Pad, ay + 0.012f, 0f), 0.014f, Ui.Dim);
        var ax = -W * 0.5f + Pad + 0.09f;
        foreach (var a in allday)
        {
            var amount = a["amount"]?.Type == JTokenType.Float || a["amount"]?.Type == JTokenType.Integer
                ? $"  ${(float)a["amount"]:0}" : "";
            var label = Ui.Clip((string)a["title"], 28) + amount;
            var cw = 0.03f + label.Length * 0.0082f;
            if (ax + cw > W * 0.5f - Pad) break;
            var c = (bool)a["urgent"] ? new Color(0.55f, 0.16f, 0.14f, 0.95f) : Ui.BgLight;
            Ui.Quad(_content, "chip", new Vector3(ax + cw * 0.5f, ay, -0.0005f), new Vector2(cw, 0.04f), c);
            Ui.Label(_content, label, new Vector3(ax + cw * 0.5f, ay + 0.009f, -0.001f), 0.014f,
                     (bool)a["done"] ? Ui.Dim : Ui.Text, TextAnchor.UpperCenter);
            ax += cw + 0.008f;
        }

        // Now.
        _nowMinutes = day["now"]?.Type == JTokenType.Integer ? (int)day["now"] : (int?)null;
        _nowFetchedAt = Time.unscaledTime;
        if (_nowMinutes.HasValue)
        {
            _nowLine = Ui.Quad(_content, "now", Vector3.zero, new Vector2(0.004f, TrackTop - TrackBottom + 0.02f), Ui.Red, order: 3).transform;
            PlaceNow();
        }
    }

    void PlaceNow()
    {
        if (_nowLine == null || !_nowMinutes.HasValue) return;
        var minutes = _nowMinutes.Value + (Time.unscaledTime - _nowFetchedAt) / 60f;
        _nowLine.localPosition = new Vector3(X(minutes), (TrackTop + TrackBottom) * 0.5f, -0.0015f);
    }

    void Update()
    {
        if (!Visible) return;
        if (Time.unscaledTime >= _nextNow)
        {
            _nextNow = Time.unscaledTime + 30f;
            PlaceNow();
        }
        if (Time.unscaledTime >= _nextRefresh) StartCoroutine(Load());
    }

    /// Development: square it up to the headset's view (see DeskBoard.PlaceForView).
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 1.6f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }
}
