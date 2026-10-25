// Jarvis's own keyboard, for the in-Jarvis browser and the PC desktop. The Quest's system keyboard
// sits wherever the headset puts it and can't be moved (Jack, 2026-10-25: "i need to be able to
// move the keyboard"), and Meta's in-app virtual keyboard isn't in this SDK any more -- so this is
// a panel of keys like the rest of Jarvis: pinch the ≡ tab (or the frame) to move it, two hands to
// size it. Where he leaves it is remembered relative to the screen it types into, so it comes back
// in the same spot next to that screen even after the screen moves. Keys go out the moment they're
// pressed: characters as text, the rest by name ("backspace", "enter", "left"...).
using System;
using System.Globalization;
using System.Linq;
using UnityEngine;

public class JarvisKeyboard : MonoBehaviour
{
    public Transform head;

    public bool Visible => _root != null;

    const float Key = 0.052f, Gap = 0.006f, Pad = 0.02f;

    static readonly string[][] Letters =
    {
        new[] { "1", "2", "3", "4", "5", "6", "7", "8", "9", "0" },
        new[] { "q", "w", "e", "r", "t", "y", "u", "i", "o", "p" },
        new[] { "a", "s", "d", "f", "g", "h", "j", "k", "l", "'" },
        new[] { "z", "x", "c", "v", "b", "n", "m", ",", ".", "/" },
    };
    static readonly string[][] Symbols =
    {
        new[] { "!", "@", "#", "$", "%", "^", "&", "*", "(", ")" },
        new[] { "-", "_", "=", "+", "[", "]", "{", "}", "\\", "|" },
        new[] { ";", ":", "\"", "<", ">", "?", "`", "~", "€", "£" },
        new[] { "1", "2", "3", "4", "5", "6", "7", "8", "9", "0" },
    };

    Transform _root, _host;
    string _hostName;
    Action<string> _text, _key;
    bool _shift, _symbols;

    /// Show the keyboard for a screen. `host` is the screen's root (its pose, not its scale, anchors the
    /// remembered spot); `name` keys that spot ("browser", "desktop").
    public void Open(Transform host, string name, Action<string> text, Action<string> key)
    {
        Close();
        _host = host;
        _hostName = name;
        _text = text;
        _key = key;
        _root = new GameObject("Keyboard").transform;
        Place();
        Build();
    }

    public void Toggle(Transform host, string name, Action<string> text, Action<string> key)
    {
        if (Visible && _hostName == name) Close();
        else Open(host, name, text, key);
    }

    public void Close()
    {
        if (_root != null) Destroy(_root.gameObject);
        _root = null;
    }

    /// The screen it types into went away.
    public void CloseFor(string name)
    {
        if (_hostName == name) Close();
    }

    // --- where it goes ----------------------------------------------------------------------------

    string PrefKey => "jarvis_keyboard_" + _hostName;

    void Place()
    {
        var saved = PlayerPrefs.GetString(PrefKey, "").Split(',');
        if (_host != null && saved.Length == 8)
        {
            var f = new float[8];
            for (var i = 0; i < 8; i++)
                float.TryParse(saved[i], NumberStyles.Float, CultureInfo.InvariantCulture, out f[i]);
            _root.SetPositionAndRotation(_host.position + _host.rotation * new Vector3(f[0], f[1], f[2]),
                                         _host.rotation * new Quaternion(f[3], f[4], f[5], f[6]));
            _root.localScale = Vector3.one * Mathf.Clamp(f[7], 0.5f, 2f);
            return;
        }
        // First time: like a laptop's keyboard -- low, close, tilted up towards him.
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
        if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
        _root.SetPositionAndRotation(head.position + flat * 0.42f + Vector3.down * 0.32f,
                                     Quaternion.LookRotation(flat, Vector3.up) * Quaternion.Euler(35f, 0f, 0f));
    }

    void Save()
    {
        if (_root == null || _host == null) return;
        var inv = Quaternion.Inverse(_host.rotation);
        var p = inv * (_root.position - _host.position);
        var r = inv * _root.rotation;
        PlayerPrefs.SetString(PrefKey, string.Join(",", new[] { p.x, p.y, p.z, r.x, r.y, r.z, r.w, _root.localScale.x }
            .Select(v => v.ToString("F4", CultureInfo.InvariantCulture))));
        PlayerPrefs.Save();
    }

    // --- the keys -----------------------------------------------------------------------------------

    void Build()
    {
        foreach (Transform c in _root) Destroy(c.gameObject);
        var cols = 11;                                           // ten keys + backspace / enter column
        var w = cols * Key + (cols - 1) * Gap + Pad * 2;
        var rows = 5;
        var h = rows * Key + (rows - 1) * Gap + Pad * 2;
        var frame = Ui.Quad(_root, "frame", new Vector3(0f, 0f, 0.004f), new Vector2(w, h), Ui.Bg, order: 0);
        var g = Ui.MakeGrabbable(frame, _root);
        g.OnPlanted += _ => Save();
        var grip = Ui.Handle(_root, new Vector3(-w * 0.5f - 0.026f, 0f, 0.002f), h * 0.6f);
        Ui.MakeGrabbable(grip, _root).OnPlanted += _ => Save();

        var left = -w * 0.5f + Pad + Key * 0.5f;
        var top = h * 0.5f - Pad - Key * 0.5f;
        float X(float col) => left + col * (Key + Gap);
        float Y(int row) => top - row * (Key + Gap);

        var grid = _symbols ? Symbols : Letters;
        for (var row = 0; row < 4; row++)
            for (var col = 0; col < 10; col++)
            {
                var ch = grid[row][col];
                var shown = _shift && !_symbols ? ch.ToUpperInvariant() : ch;
                KeyButton(shown, X(col), Y(row), 1f, () => Type(shown));
            }
        KeyButton("Del", X(10), Y(0), 1f, () => _key?.Invoke("backspace"), Ui.AccentDim);
        KeyButton("Tab", X(10), Y(1), 1f, () => _key?.Invoke("tab"), Ui.AccentDim);
        KeyButton("Enter", X(10), Y(2) - (Key + Gap) * 0.5f, 1f, () => _key?.Invoke("enter"), Ui.AccentDim, 2f);

        // Bottom row: shift, symbols, space, arrows, close.
        var y = Y(4);
        KeyButton(_shift ? "SHIFT" : "Shift", X(0) + (Key + Gap) * 0.5f, y, 2f, () =>
        {
            _shift = !_shift;
            Build();
        }, _shift ? Ui.Accent : Ui.AccentDim);
        KeyButton(_symbols ? "abc" : "?123", X(2) + (Key + Gap) * 0.5f, y, 2f, () =>
        {
            _symbols = !_symbols;
            Build();
        }, Ui.AccentDim);
        KeyButton("space", X(5) + (Key + Gap) * 0.5f, y, 4f, () => _text?.Invoke(" "));
        KeyButton("←", X(7) + (Key + Gap) * 0.5f, y, 1f, () => _key?.Invoke("left"), Ui.AccentDim);
        KeyButton("→", X(8) + (Key + Gap) * 0.5f, y, 1f, () => _key?.Invoke("right"), Ui.AccentDim);
        KeyButton("Esc", X(9) + (Key + Gap) * 0.5f, y, 1f, () => _key?.Invoke("esc"), Ui.AccentDim);
        KeyButton("×", X(10), y, 1f, Close, Ui.AccentDim);
    }

    void Type(string s)
    {
        _text?.Invoke(s);
        if (_shift)
        {
            _shift = false;                                       // one capital, like a phone
            Build();
        }
    }

    // `span` keys wide (centred at x); `tall` keys high, hanging down from y's row.
    void KeyButton(string label, float x, float y, float span, Action onPress, Color? color = null, float tall = 1f)
    {
        var size = new Vector2(Key * span + Gap * (span - 1f), Key * tall + Gap * (tall - 1f));
        var b = Ui.Button(_root, label, new Vector3(x, y, 0f), size, onPress, color, label.Length > 2 ? Key * 0.3f : Key * 0.45f);
        b.relaxedPoke = true;                                     // it's usually tilted and low: pokes come from above
    }
}
