// The wrist menu: turn your left palm toward you and Jarvis's main controls float just above it --
// no hunting for the dock. Press with the other hand (point and pinch, or poke).
//
// Left hand only: on the Quest the dominant (right) palm turned up is the system's own gesture for
// the Meta menu. The palm's facing is worked out from the joints (wrist, index and little knuckles)
// rather than a bone's axes, which differ between skeleton versions. It shows after the palm has
// faced you for a moment and goes when it turns away, so a passing hand doesn't flash it.
using System;
using System.Collections.Generic;
using UnityEngine;

public class WristMenu : MonoBehaviour
{
    public OVRHand hand;
    public OVRSkeleton skeleton;
    public Transform head;
    public readonly List<(string label, Action action)> Items = new List<(string, Action)>();

    const float ShowFacing = 0.7f, HideFacing = 0.45f;      // cos of the palm-to-face angle
    const float ShowAfter = 0.25f, HideAfter = 0.35f;

    Transform _root;
    float _facingSince = -1f, _awaySince = -1f, _nextLog;

    public bool Visible => _root != null;

    void Update()
    {
        var facing = Facing(out var palm);
        var now = Time.unscaledTime;
        if (Debug.isDebugBuild && facing > -2f && now >= _nextLog && facing > ShowFacing)
        {
            _nextLog = now + 5f;
            Debug.Log($"[Jarvis] wrist: palm facing {facing:0.00}");
        }
        if (!Visible)
        {
            if (facing >= ShowFacing)
            {
                if (_facingSince < 0f) _facingSince = now;
                if (now - _facingSince >= ShowAfter) Build();
            }
            else _facingSince = -1f;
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

    /// How squarely the palm faces his eyes (1 = straight at them), or -9 when the hand isn't
    /// tracked well enough to say.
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
        return Vector3.Dot(normal, (head.position - palm).normalized);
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

    void Build()
    {
        _facingSince = -1f;
        _awaySince = -1f;
        _root = new GameObject("WristMenu").transform;
        Facing(out var palm);
        _root.position = palm + (head.position - palm).normalized * 0.07f + Vector3.up * 0.09f;
        _root.rotation = Quaternion.LookRotation((_root.position - head.position).normalized, Vector3.up);
        const int cols = 2;
        const float bw = 0.085f, bh = 0.036f, gap = 0.006f;
        var rows = (Items.Count + cols - 1) / cols;
        var w = cols * bw + (cols + 1) * gap;
        var h = rows * bh + (rows + 1) * gap;
        Ui.Quad(_root, "bg", Vector3.zero, new Vector2(w, h), Ui.Bg, order: 0);
        for (var i = 0; i < Items.Count; i++)
        {
            var (label, action) = Items[i];
            var x = -w * 0.5f + gap + bw * 0.5f + (i % cols) * (bw + gap);
            var y = h * 0.5f - gap - bh * 0.5f - (i / cols) * (bh + gap);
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
        Debug.Log("[Jarvis] wrist menu shown");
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
