// A card Jarvis puts in front of you: a pinout, a drafted letter, a Needs item's detail.
// Comes from his show_content tool (via the live session) or from tapping something on the
// board. One at a time; the × closes it, and an optional button acts on it.
using System;
using UnityEngine;

public class CardView : MonoBehaviour
{
    public Transform head;
    public DeskBoard board;

    Transform _root;

    public void Show(string title, string body, string actionLabel = null, Action action = null)
    {
        Close();
        const float width = 0.44f;
        var wrappedBody = Ui.Wrap(body ?? "", 54, 22);
        var wrappedTitle = Ui.Wrap(title ?? "", 34, 2);
        var lines = wrappedBody.Split('\n').Length;
        var titleLines = wrappedTitle.Split('\n').Length;
        var height = 0.05f + titleLines * 0.024f + lines * 0.0185f + (actionLabel != null ? 0.06f : 0.02f);

        _root = new GameObject("Card").transform;
        Vector3 pos;
        // On the desk, a tall card is lifted so its bottom edge stays clear of the desk strip.
        if (board != null && board.Visible) pos = board.CardSpot + Vector3.up * Mathf.Max(0f, 0.1f + height * 0.5f - 0.27f);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            pos = head.position + flat * 0.55f + Vector3.down * 0.08f;
        }
        _root.position = pos;
        _root.rotation = Quaternion.LookRotation(pos - head.position, Vector3.up);

        Ui.MakeGrabbable(Ui.Quad(_root, "bg", Vector3.zero, new Vector2(width, height), Ui.Bg, order: 0), _root);
        Ui.Quad(_root, "edge", new Vector3(0f, height * 0.5f - 0.002f, -0.0005f), new Vector2(width, 0.004f), Ui.Accent);
        var left = -width * 0.5f + 0.02f;
        var top = height * 0.5f - 0.02f;
        Ui.Label(_root, wrappedTitle, new Vector3(left, top, -0.003f), 0.02f, Ui.Accent);
        Ui.Label(_root, wrappedBody, new Vector3(left, top - titleLines * 0.024f - 0.012f, -0.003f), 0.0145f, Ui.Text);
        Ui.Button(_root, "×", new Vector3(width * 0.5f - 0.025f, height * 0.5f - 0.025f, -0.003f),
                  new Vector2(0.034f, 0.034f), Close, Ui.BgLight, 0.026f);
        if (actionLabel != null)
            Ui.Button(_root, actionLabel, new Vector3(0f, -height * 0.5f + 0.032f, -0.003f), new Vector2(0.2f, 0.038f),
                      () =>
                      {
                          Close();
                          action?.Invoke();
                      }, Ui.AccentDim, 0.016f);
    }

    public void Close()
    {
        if (_root != null) Destroy(_root.gameObject);
        _root = null;
    }
}
