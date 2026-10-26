// The feel of touching Jarvis (Jack, 2026-10-26: "polished and movie or high end video game looking"
// -- he's filming TikToks of it): a ring that ripples out where a button was pressed, a soft click at
// that spot, and the fingertip cursor -- a ring on the surface under the fingertip that closes in as
// the finger comes at it, the way the Quest's own panels show where you're about to touch.
using UnityEngine;

public static class Fx
{
    static AudioClip _click, _pop;

    /// A press at `point` on a surface facing along `-forward` (Jarvis quads face their local -z).
    public static void Press(Vector3 point, Vector3 forward, Color color)
    {
        Ripple(point - forward * 0.0015f, forward, color);
        AudioSource.PlayClipAtPoint(Click(), point, 0.35f);
    }

    /// A softer sound for something appearing (the wrist menu).
    public static void Pop(Vector3 point) => AudioSource.PlayClipAtPoint(PopClip(), point, 0.25f);

    public static void Ripple(Vector3 point, Vector3 forward, Color color)
    {
        var go = new GameObject("Ripple");
        go.transform.SetPositionAndRotation(point, Quaternion.LookRotation(forward));
        go.AddComponent<RippleFx>().color = color;
    }

    // A 45 ms tick: a 2.2 kHz tone with a fast decay over a little noise -- crisp, not beepy.
    static AudioClip Click()
    {
        if (_click != null) return _click;
        const int rate = 44100, n = 2000;
        var data = new float[n];
        var rng = new System.Random(7);
        for (var i = 0; i < n; i++)
        {
            var t = i / (float)rate;
            var env = Mathf.Exp(-t * 140f);
            data[i] = env * (0.7f * Mathf.Sin(2f * Mathf.PI * 2200f * t) + 0.3f * (float)(rng.NextDouble() * 2 - 1));
        }
        _click = AudioClip.Create("jarvis-click", n, 1, rate, false);
        _click.SetData(data, 0);
        return _click;
    }

    // A rising 120 ms chirp for the wrist menu opening.
    static AudioClip PopClip()
    {
        if (_pop != null) return _pop;
        const int rate = 44100, n = 5300;
        var data = new float[n];
        var phase = 0f;
        for (var i = 0; i < n; i++)
        {
            var t = i / (float)rate;
            phase += 2f * Mathf.PI * Mathf.Lerp(900f, 1700f, t / 0.12f) / rate;
            data[i] = Mathf.Sin(phase) * Mathf.Sin(Mathf.PI * Mathf.Clamp01(t / 0.12f)) * 0.6f;
        }
        _pop = AudioClip.Create("jarvis-pop", n, 1, rate, false);
        _pop.SetData(data, 0);
        return _pop;
    }

    /// A ring in the local XY plane (its points set by SetRadius), drawn over the surface it's on.
    public static LineRenderer Ring(Transform parent, string name, Color color, float width, int segments = 40)
    {
        var lr = Ui.Line(parent, name, color, width, loop: true);
        lr.positionCount = segments;
        lr.sortingOrder = 7;
        SetRadius(lr, 0.01f);
        return lr;
    }

    public static void SetRadius(LineRenderer lr, float radius)
    {
        var n = lr.positionCount;
        for (var i = 0; i < n; i++)
        {
            var a = i * Mathf.PI * 2f / n;
            lr.SetPosition(i, new Vector3(Mathf.Cos(a) * radius, Mathf.Sin(a) * radius, 0f));
        }
    }
}

/// One ring expanding and fading where a button was pressed.
public class RippleFx : MonoBehaviour
{
    public Color color = Color.white;
    const float Life = 0.38f;
    LineRenderer _ring, _inner;
    float _t;

    void Start()
    {
        _ring = Fx.Ring(transform, "ring", color, 0.0016f);
        _inner = Fx.Ring(transform, "inner", color, 0.0008f);
    }

    void Update()
    {
        _t += Time.deltaTime;
        var k = Mathf.Clamp01(_t / Life);
        var ease = 1f - (1f - k) * (1f - k);
        SetRing(_ring, Mathf.Lerp(0.004f, 0.034f, ease), 1f - k);
        SetRing(_inner, Mathf.Lerp(0.002f, 0.018f, ease), (1f - k) * 0.6f);
        if (_t >= Life) Destroy(gameObject);
    }

    void SetRing(LineRenderer lr, float radius, float alpha)
    {
        Fx.SetRadius(lr, radius);
        var c = color;
        c.a = alpha;
        lr.startColor = lr.endColor = c;
    }
}
