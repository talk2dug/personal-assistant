// Jarvis's presence in the room: a small orb that floats a little below eye level and lazily
// follows your gaze, glows by what he's doing, and shows a caption of the conversation.
// (Phase 3 anchors it to the desk instead of following.)
using System.Collections.Generic;
using System.Text;
using UnityEngine;

public class JarvisOrb : MonoBehaviour
{
    public Transform head;
    public Renderer body;
    public TextMesh caption;
    public float distance = 0.75f;
    public float drop = 0.12f;

    [HideInInspector] public float SpeechLevel;
    [HideInInspector] public float MicLevel;
    [HideInInspector] public bool Hovered;
    /// Where he sits when there's a desk (null: follow your gaze).
    public System.Func<Vector3?> ParkAt;
    /// In his hand: stay where the hand puts it.
    public bool Held;

    static readonly Dictionary<string, Color> Glow = new Dictionary<string, Color>
    {
        { "idle", new Color(0.22f, 0.32f, 0.55f) },       // waiting for the gesture
        { "listening", new Color(0.15f, 0.75f, 1f) },     // mic open
        { "hearing", new Color(0.45f, 0.95f, 1f) },
        { "thinking", new Color(1f, 0.62f, 0.12f) },
        { "speaking", new Color(0.85f, 0.95f, 1f) },
        { "pairing", new Color(0.65f, 0.35f, 1f) },
        { "offline", new Color(0.55f, 0.12f, 0.12f) },
    };

    string _state = "offline";
    Color _color = Glow["offline"];
    float _flash;
    bool _placed, _following;
    string _status = "", _heard = "", _reply = "";
    MaterialPropertyBlock _props;
    Vector3 _baseScale;

    public float Radius => transform.lossyScale.x * 0.5f;

    void Awake()
    {
        _props = new MaterialPropertyBlock();
        _baseScale = transform.localScale;
    }

    public void SetState(string state)
    {
        if (Glow.ContainsKey(state)) _state = state;
    }

    public void Flash() => _flash = 1f;

    /// Bring him back in front of you now.
    public void Recall()
    {
        _following = true;
        _flash = 1f;
    }

    public void Status(string text)
    {
        _status = text;
        _heard = _reply = "";
        Render();
    }

    public void ShowHeard(string text)
    {
        _status = "";
        _heard = text;
        _reply = "";
        Render();
    }

    public void AppendReply(string text)
    {
        _status = "";
        _reply = (_reply + " " + text).Trim();
        if (_reply.Length > 300) _reply = "…" + _reply.Substring(_reply.Length - 300);
        Render();
    }

    /// Does this ray (a hand's or controller's aim) point at the orb?
    public bool HitBy(Ray ray)
    {
        var toCenter = transform.position - ray.origin;
        var along = Vector3.Dot(toCenter, ray.direction);
        if (along < 0f || along > 4f) return false;
        return (ray.origin + ray.direction * along - transform.position).magnitude < Radius * 2f;
    }

    void Render()
    {
        if (caption == null) return;
        var sb = new StringBuilder();
        if (_status.Length > 0) sb.Append(Wrap(_status));
        if (_heard.Length > 0) sb.Append("<color=#9aa4b2>").Append(Wrap(_heard)).Append("</color>");
        if (_reply.Length > 0)
        {
            if (sb.Length > 0) sb.Append('\n');
            sb.Append(Wrap(_reply));
        }
        caption.text = sb.ToString();
    }

    static string Wrap(string text, int width = 40)
    {
        var sb = new StringBuilder();
        foreach (var paragraph in text.Split('\n'))
        {
            var line = 0;
            foreach (var word in paragraph.Split(' '))
            {
                if (line > 0 && line + word.Length + 1 > width)
                {
                    sb.Append('\n');
                    line = 0;
                }
                else if (line > 0)
                {
                    sb.Append(' ');
                    line++;
                }
                sb.Append(word);
                line += word.Length;
            }
            sb.Append('\n');
        }
        return sb.ToString().TrimEnd('\n');
    }

    Vector3 Rest()
    {
        var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up);
        var forward = flat.sqrMagnitude > 0.01f ? flat.normalized : head.forward;
        return head.position + forward * distance + Vector3.down * drop;
    }

    void LateUpdate()
    {
        if (head == null) return;
        var dt = Time.deltaTime;

        // Where he sits: stays put while you look around a little, drifts back in front of you
        // when you turn away or walk off.
        if (!_placed && head.position.sqrMagnitude > 0.0001f)
        {
            transform.position = Rest();
            _placed = true;
        }
        // At the desk he sits on it; walk away from it and he comes with you. (Not while he's being
        // carried somewhere else by hand.)
        var park = ParkAt?.Invoke();
        if (Held)
        {
            _following = false;
        }
        else if (park.HasValue && (park.Value - head.position).magnitude < 2.5f)
        {
            transform.position = Vector3.Lerp(transform.position, park.Value, 1f - Mathf.Exp(-4f * dt));
            _following = false;
        }
        else
        {
            var toOrb = transform.position - head.position;
            var angle = Vector3.Angle(Vector3.ProjectOnPlane(head.forward, Vector3.up),
                                      Vector3.ProjectOnPlane(toOrb, Vector3.up));
            if (angle > 50f || toOrb.magnitude > 1.6f || toOrb.magnitude < 0.35f) _following = true;
            if (_following)
            {
                transform.position = Vector3.Lerp(transform.position, Rest(), 1f - Mathf.Exp(-3f * dt));
                if ((transform.position - Rest()).magnitude < 0.03f) _following = false;
            }
        }

        // How he looks: colour by state, breathing when idle, pulsing with his own voice.
        _color = Color.Lerp(_color, Glow[_state], 1f - Mathf.Exp(-6f * dt));
        _flash = Mathf.Max(0f, _flash - dt * 2.5f);
        var t = Time.time;
        var pulse = _state switch
        {
            "speaking" => 1f + Mathf.Clamp01(SpeechLevel * 6f) * 0.25f,
            "thinking" => 1f + Mathf.Sin(t * 6f) * 0.05f,
            "listening" => 1f + Mathf.Clamp01(MicLevel * 8f) * 0.15f,
            _ => 1f + Mathf.Sin(t * 1.5f) * 0.03f,
        };
        var scale = pulse + _flash * 0.15f + (Hovered ? 0.12f : 0f);
        transform.localScale = _baseScale * scale;
        var bright = _color * (1f + _flash * 0.6f);
        bright.a = 1f;
        _props.SetColor("_Color", bright);
        body.SetPropertyBlock(_props);

        if (caption != null)
        {
            caption.transform.position = transform.position + Vector3.up * (Radius + 0.05f);
            caption.transform.rotation = Quaternion.LookRotation(caption.transform.position - head.position, Vector3.up);
        }
    }
}
