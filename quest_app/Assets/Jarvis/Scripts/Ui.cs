// A tiny world-space UI kit for the headset: translucent panels, text, buttons and lines,
// all built from code (quads + TextMesh + LineRenderer) so the whole UI lives in scripts and
// builds headless. Materials come from the scene (UiAssets) so their shaders ship in the build.
using System;
using System.Collections.Generic;
using System.Text;
using UnityEngine;

public static class Ui
{
    public const int Layer = 5;                       // Unity's built-in "UI" layer: everything you can point at
    public static Material PanelMat, PanelBackMat, LineMat, TextMat, VideoMat, HoleMat, ModelMat;
    public static Font Font;

    public static readonly Color Bg = new Color(0.035f, 0.06f, 0.085f, 0.88f);
    public static readonly Color BgLight = new Color(0.09f, 0.14f, 0.19f, 0.92f);
    public static readonly Color Accent = new Color(0.25f, 0.78f, 0.98f, 1f);
    public static readonly Color AccentDim = new Color(0.16f, 0.45f, 0.6f, 1f);
    public static readonly Color Text = new Color(0.88f, 0.93f, 0.97f, 1f);
    public static readonly Color Dim = new Color(0.55f, 0.63f, 0.7f, 1f);
    public static readonly Color Amber = new Color(1f, 0.7f, 0.2f, 1f);
    public static readonly Color Red = new Color(1f, 0.36f, 0.32f, 1f);
    public static readonly Color Green = new Color(0.35f, 0.9f, 0.55f, 1f);
    public static readonly Color Sticky = new Color(0.98f, 0.85f, 0.36f, 0.96f);
    public static readonly Color StickyText = new Color(0.16f, 0.13f, 0.05f, 1f);

    static MaterialPropertyBlock _mpb;

    public static void SetColor(Renderer r, Color c)
    {
        _mpb ??= new MaterialPropertyBlock();
        r.GetPropertyBlock(_mpb);
        _mpb.SetColor("_Color", c);
        r.SetPropertyBlock(_mpb);
    }

    public static Transform Node(Transform parent, string name, Vector3 localPos, Quaternion? localRot = null)
    {
        var t = new GameObject(name).transform;
        t.SetParent(parent, false);
        t.localPosition = localPos;
        t.localRotation = localRot ?? Quaternion.identity;
        return t;
    }

    /// A flat rectangle; (0,0) is its centre, +y up, facing -z (towards whoever reads it).
    /// order: 0 for a panel's background, 1+ for what sits on it -- transparent quads are drawn
    /// back to front by centre distance, which puts a small button BEHIND the big panel it's on.
    public static Renderer Quad(Transform parent, string name, Vector3 localPos, Vector2 size, Color color, int order = 1)
    {
        var go = GameObject.CreatePrimitive(PrimitiveType.Quad);
        go.name = name;
        UnityEngine.Object.Destroy(go.GetComponent<Collider>());
        go.transform.SetParent(parent, false);
        go.transform.localPosition = localPos;
        go.transform.localScale = new Vector3(size.x, size.y, 1f);
        var r = go.GetComponent<Renderer>();
        // A background hides what's behind it (other panels' buttons and text); what sits on it doesn't.
        r.sharedMaterial = order == 0 && PanelBackMat != null ? PanelBackMat : PanelMat;
        r.shadowCastingMode = UnityEngine.Rendering.ShadowCastingMode.Off;
        r.receiveShadows = false;
        r.sortingOrder = order;
        SetColor(r, color);
        return r;
    }

    /// Text whose line height is `lineHeight` metres. Anchor decides what localPos means.
    public static TextMesh Label(Transform parent, string text, Vector3 localPos, float lineHeight, Color color,
                                 TextAnchor anchor = TextAnchor.UpperLeft, string name = "Label")
    {
        var go = new GameObject(name);
        go.transform.SetParent(parent, false);
        go.transform.localPosition = localPos + new Vector3(0, 0, -0.002f);   // a hair in front of its panel
        var tm = go.AddComponent<TextMesh>();
        tm.font = Font;
        tm.fontSize = 64;
        tm.characterSize = lineHeight * 10f / 64f;
        tm.anchor = anchor;
        tm.alignment = anchor == TextAnchor.UpperCenter || anchor == TextAnchor.MiddleCenter || anchor == TextAnchor.LowerCenter
            ? TextAlignment.Center
            : anchor == TextAnchor.UpperRight || anchor == TextAnchor.MiddleRight || anchor == TextAnchor.LowerRight
                ? TextAlignment.Right : TextAlignment.Left;
        tm.richText = true;
        tm.color = color;
        tm.text = text;
        var mr = go.GetComponent<MeshRenderer>();
        mr.sharedMaterial = TextMat;
        mr.sortingOrder = 5;
        return tm;
    }

    public static UiButton Button(Transform parent, string label, Vector3 localPos, Vector2 size, Action onClick,
                                  Color? color = null, float textHeight = 0f, Color? textColor = null)
    {
        var bg = Quad(parent, "Button " + label, localPos, size, color ?? BgLight);
        bg.gameObject.layer = Layer;
        var box = bg.gameObject.AddComponent<BoxCollider>();
        box.size = new Vector3(1f, 1f, 0.02f / Mathf.Max(0.001f, 1f));
        var text = Label(bg.transform.parent, label, localPos, textHeight > 0 ? textHeight : size.y * 0.42f,
                         textColor ?? Text, TextAnchor.MiddleCenter, "Text " + label);
        var b = bg.gameObject.AddComponent<UiButton>();
        b.Init(bg, text, color ?? BgLight, onClick);
        return b;
    }

    /// A grip tab to move a bar of buttons (the dock, the rover strip) by: the buttons cover the
    /// bar's own background, so there was nothing left to grab (Jack, 2026-10-13: "I need the
    /// ability to move the menu buttons, they get in the way"). Returns the tab's quad.
    public static Renderer Handle(Transform parent, Vector3 localPos, float height = 0.06f)
    {
        var tab = Quad(parent, "Move handle", localPos, new Vector2(0.04f, height), AccentDim, order: 0);
        Label(parent, "≡", localPos + new Vector3(0f, 0f, -0.002f), height * 0.45f, Text, TextAnchor.MiddleCenter, "Move handle label");
        return tab;
    }

    /// Make this quad the handle that moves `target` when grabbed (pinch and hold on it).
    public static Grabbable MakeGrabbable(Renderer quad, Transform target, string key = null)
    {
        quad.gameObject.layer = Layer;
        var box = quad.gameObject.AddComponent<BoxCollider>();
        box.size = new Vector3(1f, 1f, 0.01f);
        var g = quad.gameObject.AddComponent<Grabbable>();
        g.target = target;
        g.key = key;
        return g;
    }

    public static LineRenderer Line(Transform parent, string name, Color color, float width, bool loop = false)
    {
        var go = new GameObject(name);
        go.transform.SetParent(parent, false);
        var lr = go.AddComponent<LineRenderer>();
        lr.sharedMaterial = LineMat;
        lr.useWorldSpace = false;
        lr.loop = loop;
        lr.startWidth = lr.endWidth = width;
        lr.startColor = lr.endColor = color;
        lr.numCapVertices = 2;
        lr.sortingOrder = 3;
        lr.shadowCastingMode = UnityEngine.Rendering.ShadowCastingMode.Off;
        lr.receiveShadows = false;
        lr.positionCount = 0;
        return lr;
    }

    /// Word-wrap to `width` characters, at most `maxLines` lines (the last gets an ellipsis).
    public static string Wrap(string text, int width, int maxLines = 99)
    {
        var lines = new List<string>();
        foreach (var paragraph in (text ?? "").Replace("\r", "").Split('\n'))
        {
            var line = new StringBuilder();
            foreach (var word in paragraph.Split(' '))
            {
                if (word.Length == 0) continue;
                if (line.Length > 0 && line.Length + 1 + word.Length > width)
                {
                    lines.Add(line.ToString());
                    line.Clear();
                }
                if (line.Length > 0) line.Append(' ');
                line.Append(word.Length > width ? word.Substring(0, width) : word);
            }
            lines.Add(line.ToString());
        }
        if (lines.Count > maxLines)
        {
            lines = lines.GetRange(0, maxLines);
            var last = lines[maxLines - 1];
            lines[maxLines - 1] = (last.Length > width - 1 ? last.Substring(0, width - 1) : last) + "…";
        }
        return string.Join("\n", lines);
    }

    public static string Clip(string text, int n) =>
        string.IsNullOrEmpty(text) ? "" : (text.Length <= n ? text : text.Substring(0, n - 1) + "…");

    public static string Hex(Color c) => "#" + ColorUtility.ToHtmlStringRGB(c);
}

/// Anything you can point at and pinch (or poke). Hover brightens it.
public class UiButton : MonoBehaviour
{
    public Action OnClick;
    public Action<bool> OnHover;
    /// Never shows: no hover tint, no press flash (a hidden control).
    public bool Silent;
    /// On something that moves with a hand (the wrist menu): a fingertip press counts when the tip is
    /// on the button's face side now, instead of having to have approached from in front.
    public bool relaxedPoke;
    Renderer _bg;
    TextMesh _text;
    Color _normal;
    bool _hovered, _textured;
    Vector3 _scale, _bgRest, _textRest;
    float _flash, _push;

    public void Init(Renderer bg, TextMesh text, Color normal, Action onClick)
    {
        _bg = bg;
        _text = text;
        _normal = normal;
        OnClick = onClick;
        if (bg != null) _bgRest = bg.transform.localPosition;
        if (text != null) _textRest = text.transform.localPosition;
    }

    public void SetLabel(string label)
    {
        if (_text != null) _text.text = label;
    }

    public void SetColor(Color normal)
    {
        _normal = normal;
        Ui.SetColor(_bg, normal);
    }

    /// Showing a picture now: hover grows it instead of tinting it.
    public void SetTextured()
    {
        _textured = true;
        _scale = transform.localScale;
    }

    public void SetHover(bool on)
    {
        if (_hovered == on) return;
        _hovered = on;
        OnHover?.Invoke(on);
        Refresh();
    }

    public void Press() => PressAt(transform.position);

    /// Pressed at this point (where the fingertip met it): it sinks in, flashes, and a ring ripples out
    /// from the touch with a click (Fx).
    public void PressAt(Vector3 point)
    {
        _flash = 1f;
        if (!Silent && _bg != null)
        {
            _push = 1f;
            Fx.Press(point, transform.forward, Ui.Accent);
        }
        try { OnClick?.Invoke(); }
        catch (Exception e) { Debug.LogException(e); }
    }

    void Refresh()
    {
        if (Silent) return;
        if (_textured)
        {
            transform.localScale = _scale * (_hovered ? 1.06f : 1f);
            return;
        }
        if (_bg == null) return;
        var c = _normal;
        if (_hovered) c = Color.Lerp(c, Ui.Accent, 0.35f);
        if (_flash > 0f) c = Color.Lerp(c, Color.white, _flash * 0.5f);
        c.a = Mathf.Max(_normal.a, 0.9f);
        Ui.SetColor(_bg, c);
    }

    void Update()
    {
        if (_push > 0f)
        {
            // In by 3 mm and back out over a fifth of a second, label with it.
            _push = Mathf.Max(0f, _push - Time.deltaTime * 5f);
            var depth = Mathf.Sin(_push * Mathf.PI) * 0.003f;
            if (_bg != null) _bg.transform.localPosition = _bgRest + new Vector3(0f, 0f, depth);
            if (_text != null) _text.transform.localPosition = _textRest + new Vector3(0f, 0f, depth);
        }
        if (_flash <= 0f) return;
        _flash = Mathf.Max(0f, _flash - Time.deltaTime * 4f);
        Refresh();
    }
}
