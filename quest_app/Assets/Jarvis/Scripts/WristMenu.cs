// The wrist menu: Jarvis's main controls, called up two ways (Jack, 2026-10-26: "make that show when i
// flip my hand over or a finger gesture"):
//   * flip your LEFT hand over -- palm up, or palm toward your face -- and the menu rides just above it;
//     turn the hand back and it goes;
//   * tap thumb to MIDDLE finger (either hand) and it opens in front of you, staying until you press
//     something, do the gesture again, or leave it for ten seconds.
// Press with the other hand (poke, or point and pinch).
//
// Left palm only for the flip: on the Quest the right palm turned toward you is the system's own gesture
// for the Meta menu. The palm's facing is worked out from the joints (wrist, index and little knuckles)
// rather than a bone's axes, which differ between skeleton versions. It springs open (scale + a soft
// chirp) and folds away, so it reads as one object arriving rather than quads popping in.
using System;
using System.Collections.Generic;
using UnityEngine;

public class WristMenu : MonoBehaviour
{
    public OVRHand hand;                       // the left hand: the flip
    public OVRSkeleton skeleton;
    public OVRHand otherHand;                  // the right hand: middle-finger tap only
    public Transform head;
    public readonly List<(string label, Action action)> Items = new List<(string, Action)>();

    const float ShowFacing = 0.6f, HideFacing = 0.35f;      // cos of the palm-to-face / palm-to-sky angle
    const float ShowAfter = 0.15f, HideAfter = 0.35f;
    const float TapHold = 0.08f, TapCooldown = 0.7f, GestureTimeout = 10f;

    Transform _root;
    bool _byGesture;
    float _facingSince = -1f, _awaySince = -1f, _nextLog, _shownAt, _open;
    readonly float[] _middleSince = { -1f, -1f };
    float _lastTap = -9f;

    public bool Visible => _root != null;

    void Update()
    {
        var now = Time.unscaledTime;
        if (MiddleTap(0, hand, now) || MiddleTap(1, otherHand, now))
        {
            if (Visible) Hide();
            else Show(byGesture: true);
        }
        Animate();

        var facing = Facing(out var palm);
        if (Debug.isDebugBuild && facing > ShowFacing && now >= _nextLog)
        {
            _nextLog = now + 5f;
            Debug.Log($"[Jarvis] wrist: palm facing {facing:0.00}");
        }
        if (!Visible)
        {
            if (facing >= ShowFacing)
            {
                if (_facingSince < 0f) _facingSince = now;
                if (now - _facingSince >= ShowAfter) Show(byGesture: false);
            }
            else _facingSince = -1f;
            return;
        }
        if (_byGesture)
        {
            if (now - _shownAt > GestureTimeout) Hide();
            return;
        }
        if (facing < HideFacing)
        {
            if (_awaySince < 0f) _awaySince = now;
            if (now - _awaySince >= HideAfter) Hide();
            return;
        }
        _awaySince = -1f;
        // Ride just above the palm, toward the eyes, facing them.
        var toHead = (head.position - palm).normalized;
        _root.position = Vector3.Lerp(_root.position, palm + toHead * 0.07f + Vector3.up * 0.09f, 0.5f);
        _root.rotation = Quaternion.LookRotation((_root.position - head.position).normalized, Vector3.up);
    }

    /// Thumb to middle finger (not index -- that's the system's pinch), held a moment: one tap.
    bool MiddleTap(int i, OVRHand h, float now)
    {
        if (h == null || !h.IsTracked || !h.IsDataHighConfidence) return false;
        var middle = h.GetFingerIsPinching(OVRHand.HandFinger.Middle) && !h.GetFingerIsPinching(OVRHand.HandFinger.Index);
        if (!middle)
        {
            _middleSince[i] = -1f;
            return false;
        }
        if (_middleSince[i] < 0f) _middleSince[i] = now;
        if (_middleSince[i] > 0f && now - _middleSince[i] >= TapHold && now - _lastTap > TapCooldown)
        {
            _lastTap = now;
            _middleSince[i] = 0f;                 // fires once per touch
            Debug.Log($"[Jarvis] wrist: middle-finger tap ({(i == 0 ? "left" : "right")})");
            return true;
        }
        return false;
    }

    /// How squarely the left palm faces his eyes or the sky (1 = straight at them), or -9 when the hand
    /// isn't tracked well enough to say. Palm up counts: that's "flipping it over".
    float Facing(out Vector3 palm)
    {
        palm = default;
        if (hand == null || head == null || !hand.IsTracked || !hand.IsDataHighConfidence) return -9f;
        if (!Bone(OVRSkeleton.BoneId.XRHand_Wrist, out var wrist) ||
            !Bone(OVRSkeleton.BoneId.XRHand_IndexProximal, out var index) ||
            !Bone(OVRSkeleton.BoneId.XRHand_LittleProximal, out var little)) return -9f;
        // Left hand, palm toward you, fingers up: index on the right, little finger on the left, and
        // (little - wrist) x (index - wrist) points out of the palm.
        var normal = Vector3.Cross(little - wrist, index - wrist).normalized;
        palm = (wrist + index + little) / 3f;
        return Mathf.Max(Vector3.Dot(normal, (head.position - palm).normalized), Vector3.Dot(normal, Vector3.up));
    }

    bool Bone(OVRSkeleton.BoneId id, out Vector3 position)
    {
        position = default;
        if (skeleton == null || !skeleton.IsInitialized || !skeleton.IsDataValid || skeleton.Bones == null) return false;
        foreach (var b in skeleton.Bones)
            if (b.Id == id)
            {
                position = b.Transform.position;
                return true;
            }
        return false;
    }

    void Show(bool byGesture)
    {
        _facingSince = -1f;
        _awaySince = -1f;
        _byGesture = byGesture;
        _shownAt = Time.unscaledTime;
        _open = 0f;
        _root = new GameObject("WristMenu").transform;
        if (byGesture)
        {
            // In front of him, a little below eye level, like a tablet held up.
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            _root.position = head.position + flat * 0.4f + Vector3.down * 0.12f;
        }
        else
        {
            Facing(out var palm);
            _root.position = palm + (head.position - palm).normalized * 0.07f + Vector3.up * 0.09f;
        }
        _root.rotation = Quaternion.LookRotation((_root.position - head.position).normalized, Vector3.up);
        _root.localScale = Vector3.one * 0.01f;
        const int cols = 2;
        const float bw = 0.085f, bh = 0.036f, gap = 0.006f;
        var rows = (Items.Count + cols - 1) / cols;
        var w = cols * bw + (cols + 1) * gap;
        var h = rows * bh + (rows + 1) * gap + 0.016f;
        Ui.Quad(_root, "bg", Vector3.zero, new Vector2(w, h), Ui.Bg, order: 0);
        Ui.Label(_root, "<b>J.A.R.V.I.S.</b>", new Vector3(0f, h * 0.5f - 0.006f, 0f), 0.007f, Ui.Accent, TextAnchor.UpperCenter, "title");
        for (var i = 0; i < Items.Count; i++)
        {
            var (label, action) = Items[i];
            var x = -w * 0.5f + gap + bw * 0.5f + (i % cols) * (bw + gap);
            var y = h * 0.5f - 0.016f - gap - bh * 0.5f - (i / cols) * (bh + gap);
            var a = action;
            var b = Ui.Button(_root, label, new Vector3(x, y, -0.002f), new Vector2(bw, bh), () =>
            {
                a?.Invoke();
                Hide();
            }, Ui.BgLight, 0.016f);
            // The menu moves with his left hand, so "came from the front" can't be judged from where
            // the fingertip was a moment ago -- it's checked against where it is now instead.
            b.relaxedPoke = true;
        }
        Fx.Pop(_root.position);
        Debug.Log($"[Jarvis] wrist menu shown ({(byGesture ? "gesture" : "palm")})");
    }

    /// Spring open: a quick overshoot to full size, eased.
    void Animate()
    {
        if (_root == null || _open >= 1f) return;
        _open = Mathf.Min(1f, _open + Time.unscaledDeltaTime / 0.22f);
        var t = _open;
        var s = 1f + 0.12f * Mathf.Sin(t * Mathf.PI) * (1f - t) * 3f;      // overshoot, settles at 1
        _root.localScale = Vector3.one * Mathf.Lerp(0.6f, 1f, 1f - (1f - t) * (1f - t)) * s;
    }

    void Hide()
    {
        if (_root == null) return;
        Destroy(_root.gameObject);
        _root = null;
        _facingSince = -1f;
        _awaySince = -1f;
    }
}
