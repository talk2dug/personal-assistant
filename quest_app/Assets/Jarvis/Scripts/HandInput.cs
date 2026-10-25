// Everything you can do with your hands (or controllers):
//   touch   -- NEAR things, hands work like hands (Jack, 2026-10-13: "I want to use my hands, to
//              touch buttons, to grab things, to rotate things instead of pointing and clicking"):
//              within ~10 cm of a panel, button or part the ray goes away for that hand, and
//              * poke    -- push a button with your fingertip (it lights as the finger comes in)
//              * grab    -- pinch right at a panel/card/part (grip on a controller): it's in your hand,
//                           moving and turning with it, until you let go
//              * 2 hands -- grab it with the other hand too: turn it with both hands; stretch or
//                           squeeze a panel to resize it
//   point   -- FAR things: a ray comes out of each tracked hand; a dot shows what it's on
//   pinch   -- thumb + index on a button presses it (trigger on a controller)
//   drag    -- pinch and hold on a far panel/card/canvas, move it (push it away or pull it in by
//              moving your hand; on a controller the thumbstick does it too), let go to plant it there
// Raw pinches with their 3D point also go to desk drawing (Capture). "Pointers off" hides the rays.
using System;
using UnityEngine;

public class HandInput : MonoBehaviour
{
    public OVRHand leftHand, rightHand;
    public OVRSkeleton leftSkeleton, rightSkeleton;
    public Transform trackingSpace;
    public Transform head;

    public event Action<bool, Vector3> OnPinchDown;      // (isRight, point) -- not on a button/panel
    public event Action<bool, Vector3> OnPinchHeld;
    public event Action<bool, Vector3> OnPinchUp;

    /// While true, pinches go to desk drawing only.
    public bool Capture;
    /// False: no rays at all -- hands only work on what they touch ("pointers off").
    public bool RaysEnabled = true;

    const float NearZone = 0.10f;        // a hand this close to anything on the UI layer works by touch
    const float NearGrab = 0.035f;       // a pinch this close to something grabs it directly
    readonly bool[] _grabInput = new bool[4];
    readonly Vector3[] _grabPoint = new Vector3[4];
    bool _direct;                        // the current grab is in the hand (not at the end of a ray)
    int _grab2By = -1;                   // the second hand on a direct grab
    Vector3 _dOffPos;
    Quaternion _dOffRot;
    Vector3 _two0Vec, _two0Mid, _two0Pos, _two0Scale;
    Quaternion _two0Rot;

    static readonly string[] Sources = { "left hand", "right hand", "left controller", "right controller" };
    const float MaxRay = 5f;
    const float HoverBeforePress = 0.08f;
    const float IdleRay = 0.35f;                         // the ray's length when it's on nothing

    readonly bool[] _pinching = new bool[4];
    readonly UiButton[] _hover = new UiButton[4];
    readonly float[] _hoverSince = new float[4];
    readonly LineRenderer[] _rays = new LineRenderer[4];
    readonly Transform[] _dots = new Transform[4];
    readonly PointerSurface[] _surfaceHover = new PointerSurface[4];
    readonly PointerSurface[] _surfacePressed = new PointerSurface[4];

    // The one thing being dragged, and by which pointer.
    Grabbable _grab;
    int _grabBy = -1;
    float _grabDist, _grabReach0, _grabStartDist;
    Vector3 _grabOffset;

    UiButton _poked;
    float _pokeCooldown, _nextDiag, _worstFrame;
    int _frames;

    void Start()
    {
        for (var i = 0; i < 4; i++)
        {
            _rays[i] = Ui.Line(transform, "Ray " + Sources[i], new Color(0.45f, 0.85f, 1f, 0.6f), 0.0022f);
            _rays[i].useWorldSpace = true;
            var dot = Ui.Quad(transform, "Dot " + Sources[i], Vector3.zero, new Vector2(0.012f, 0.012f), new Color(0.7f, 0.95f, 1f, 1f), 6);
            _dots[i] = dot.transform;
            _dots[i].gameObject.SetActive(false);
        }
    }

    void Update()
    {
        Pointer(0, leftHand, null);
        Pointer(1, rightHand, null);
        Pointer(2, null, OVRInput.Controller.LTouch);
        Pointer(3, null, OVRInput.Controller.RTouch);
        Poke();
        _frames++;
        // A frame over 5 s is the app having been paused (headset off, a system menu), not lag.
        if (Time.unscaledDeltaTime < 5f && Time.frameCount > 300) _worstFrame = Mathf.Max(_worstFrame, Time.unscaledDeltaTime);
        if (Debug.isDebugBuild && Time.time >= _nextDiag)
        {
            // Frame rate and the worst frame in the window: "it got real laggy" (2026-10-13) left no
            // trace in the log to find the cause from.
            var fps = _frames / Mathf.Max(0.001f, 3f + (Time.time - _nextDiag));
            _nextDiag = Time.time + 3f;
            var ts = trackingSpace != null ? $" | space {trackingSpace.position:F2} yaw {trackingSpace.eulerAngles.y:0}" : "";
            Debug.Log($"[Jarvis] hands: L {Describe(leftHand, leftSkeleton)} | R {Describe(rightHand, rightSkeleton)}{ts} | fps {fps:0} worst {_worstFrame * 1000f:0}ms");
            _frames = 0;
            _worstFrame = 0f;
        }
    }

    static string Describe(OVRHand h, OVRSkeleton s)
    {
        if (h == null) return "none";
        return $"tracked={h.IsTracked} conf={h.IsDataHighConfidence} pointer={h.IsPointerPoseValid} " +
               $"pinch={h.GetFingerIsPinching(OVRHand.HandFinger.Index)}({h.GetFingerPinchStrength(OVRHand.HandFinger.Index):0.00}) " +
               $"skel={(s != null && s.IsInitialized ? s.Bones?.Count ?? 0 : -1)}";
    }

    void Pointer(int i, OVRHand hand, OVRInput.Controller? controller)
    {
        Ray ray;
        bool pinch;
        Vector3 pinchPoint;
        if (hand != null)
        {
            if (!hand.IsTracked || !hand.IsPointerPoseValid)
            {
                Lost(i);
                return;
            }
            // OVRHand leaves its PointerPose unparented, in raw tracking-space coordinates, while
            // everything else (head, hand anchors, controllers below) sits under TrackingSpace. When
            // that moves -- the room's world lock re-aligning, a recenter on coming back from another
            // app -- the rays went somewhere else entirely (Jack, 2026-10-11, after closing Prime:
            // "what i was pointing at isnt where the blue line went"). Map it the same way.
            var pp = hand.PointerPose;
            ray = trackingSpace != null
                ? new Ray(trackingSpace.TransformPoint(pp.localPosition), trackingSpace.rotation * (pp.localRotation * Vector3.forward))
                : new Ray(pp.position, pp.forward);
            pinch = hand.GetFingerIsPinching(OVRHand.HandFinger.Index);
            pinchPoint = PinchPoint(i == 1, hand);
            _handRot[i] = hand.transform.rotation;
        }
        else
        {
            var c = controller.Value;
            if (!OVRInput.IsControllerConnected(c) || trackingSpace == null)
            {
                Lost(i);
                return;
            }
            var pos = trackingSpace.TransformPoint(OVRInput.GetLocalControllerPosition(c));
            var rot = trackingSpace.rotation * OVRInput.GetLocalControllerRotation(c);
            ray = new Ray(pos, rot * Vector3.forward);
            pinch = OVRInput.Get(OVRInput.Button.PrimaryIndexTrigger, c);
            pinchPoint = pos;
            _handRot[i] = rot;
        }

        // Near things: work by touch, not by ray. (Not while this hand is dragging something by its
        // ray, or holding the desktop's screen.)
        _grabPoint[i] = pinchPoint;
        var grabInput = hand != null ? pinch : OVRInput.Get(OVRInput.Button.PrimaryHandTrigger, controller.Value);
        if (!Capture && (_grabBy != i || _direct) && _surfacePressed[i] == null
            && NearField(i, hand != null ? (i == 1 ? rightSkeleton : leftSkeleton) : null, grabInput, pinchPoint))
        {
            HideRay(i);
            _pinching[i] = pinch;
            return;
        }

        // What it's on.
        UiButton button = null;
        Grabbable grabbable = null;
        PointerSurface surface = null;
        var end = ray.origin + ray.direction * IdleRay;
        var onSomething = false;
        var hitPoint = end;
        // While this hand carries a panel, nothing under the ray counts. The desktop's screen (a
        // PointerSurface) used to take those frames: the drag only moved while the ray was on the
        // bezel, so it stuttered, and letting go over the screen never planted it (2026-10-11).
        if (!Capture && _grabBy != i && Physics.Raycast(ray, out var hit, MaxRay, 1 << Ui.Layer, QueryTriggerInteraction.Collide))
        {
            button = hit.collider.GetComponent<UiButton>();
            grabbable = button == null ? hit.collider.GetComponent<Grabbable>() : null;
            surface = button == null && grabbable == null ? hit.collider.GetComponent<PointerSurface>() : null;
            end = hitPoint = hit.point;
            onSomething = true;
        }
        if (_grabBy == i && _grab != null) end = _grab.target.position;

        if (!RaysEnabled)
        {
            HideRay(i);
            _pinching[i] = pinch;
            return;
        }

        // Draw it.
        var line = _rays[i];
        line.positionCount = 2;
        line.SetPosition(0, ray.origin + ray.direction * 0.04f);
        line.SetPosition(1, end);
        var color = pinch ? new Color(1f, 1f, 1f, 0.9f) : new Color(0.45f, 0.85f, 1f, onSomething ? 0.75f : 0.35f);
        line.startColor = line.endColor = color;
        _dots[i].gameObject.SetActive(onSomething);
        if (onSomething)
        {
            _dots[i].position = end - ray.direction * 0.004f;
            _dots[i].rotation = Quaternion.LookRotation(ray.direction);
            _dots[i].localScale = Vector3.one * (pinch ? 0.016f : 0.012f) * Mathf.Max(1f, Vector3.Distance(ray.origin, end));
        }

        if (_hover[i] != button)
        {
            _hover[i]?.SetHover(false);
            button?.SetHover(true);
            _hover[i] = button;
            _hoverSince[i] = Time.time;
        }

        var was = _pinching[i];
        _pinching[i] = pinch;
        var isRight = i % 2 == 1;

        // A surface (the desktop) gets every move, and its own presses -- a drag keeps going
        // even when the ray slides off its edge.
        var pressedSurface = _surfacePressed[i];
        if (pressedSurface != null)
        {
            if (pressedSurface.Project(ray, out var duv)) pressedSurface.Hover(duv);
            if (!pinch)
            {
                pressedSurface.Up(pressedSurface.Project(ray, out var uuv) ? uuv : pressedSurface.UV(hitPoint));
                _surfacePressed[i] = null;
            }
            return;
        }
        if (_surfaceHover[i] != surface)
        {
            _surfaceHover[i]?.Exit();
            _surfaceHover[i] = surface;
        }
        if (surface != null)
        {
            var uv = surface.UV(hitPoint);
            surface.Hover(uv);
            if (pinch && !was)
            {
                surface.Down(uv);
                _surfacePressed[i] = surface;
            }
            return;
        }

        if (pinch && !was)
        {
            if (button != null && !Capture)
            {
                if (Time.time - _hoverSince[i] >= HoverBeforePress)
                {
                    Debug.Log($"[Jarvis] {Sources[i]} pressed {button.name}");
                    button.Press();
                }
            }
            else if (grabbable != null && _grab == null && !Capture)
            {
                BeginGrab(i, grabbable, ray, hitPoint, pinchPoint);
            }
            else
            {
                OnPinchDown?.Invoke(isRight, pinchPoint);
            }
        }
        else if (pinch)
        {
            if (_grabBy == i) Drag(ray, pinchPoint, controller);
            else OnPinchHeld?.Invoke(isRight, pinchPoint);
        }
        else if (was)
        {
            if (_grabBy == i) EndGrab();
            else OnPinchUp?.Invoke(isRight, pinchPoint);
        }
    }

    void Lost(int i)
    {
        if (_surfacePressed[i] != null)
        {
            _surfacePressed[i].Up(new Vector2(-1f, -1f));
            _surfacePressed[i] = null;
        }
        if (_surfaceHover[i] != null)
        {
            _surfaceHover[i].Exit();
            _surfaceHover[i] = null;
        }
        _rays[i].positionCount = 0;
        _dots[i].gameObject.SetActive(false);
        if (_hover[i] != null)
        {
            _hover[i].SetHover(false);
            _hover[i] = null;
        }
        if (_direct && (_grabBy == i || _grab2By == i)) ReleaseHand(i);
        else if (_grabBy == i) EndGrab();
        _grabInput[i] = false;
        if (_pinching[i])
        {
            _pinching[i] = false;
            OnPinchUp?.Invoke(i % 2 == 1, Vector3.zero);
        }
    }

    // --- grabbing ----------------------------------------------------------------------------

    // Push/pull is measured from the hand itself (the pinch point between thumb and index tips):
    // the hand's pointer-pose origin is smoothed by the system to keep the ray steady, and reaching
    // out barely moved it (Jack, 2026-10-11: "I can move them but not change their depth").
    void BeginGrab(int i, Grabbable g, Ray ray, Vector3 point, Vector3 hand)
    {
        if (g.target == null) return;
        _grab = g;
        _grabBy = i;
        _grabDist = _grabStartDist = Vector3.Distance(ray.origin, point);
        _grabOffset = g.target.position - point;
        _grabReach0 = Reach(hand);
        _grabHandRot0 = _handRot[i];
        _grabRot0 = g.target.rotation;
        _free = new Pose(g.target.position, g.target.rotation);
        Debug.Log($"[Jarvis] {Sources[i]} grabbed {g.target.name}");
        g.Grabbed();
    }

    // Each hand's (or controller's) orientation this frame, for parts that turn with the hand.
    readonly Quaternion[] _handRot = { Quaternion.identity, Quaternion.identity, Quaternion.identity, Quaternion.identity };
    Quaternion _grabHandRot0, _grabRot0;
    Pose _free;                       // where the hand alone would put a constrained (snapping) part

    void Drag(Ray ray, Vector3 hand, OVRInput.Controller? controller)
    {
        if (_grab == null || _grab.target == null)
        {
            _grab = null;
            _grabBy = -1;
            return;
        }
        // On a controller the thumbstick pushes (up) and pulls (down) as well.
        if (controller.HasValue)
            _grabDist = Mathf.Clamp(_grabDist + OVRInput.Get(OVRInput.Axis2D.PrimaryThumbstick, controller.Value).y * 1.5f * Time.deltaTime, 0.25f, 4f);
        // Moving your hand away from your body pushes it further; pulling back brings it in.
        var dist = Mathf.Clamp(_grabDist + (Reach(hand) - _grabReach0) * PushGain, 0.25f, 4f);
        var pos = ray.origin + ray.direction * dist + _grabOffset;
        if (_grab.followHand)
        {
            // A part: it turns with the wrist, and the builder may snap it onto another part.
            var i = Mathf.Clamp(_grabBy, 0, _handRot.Length - 1);
            _free = new Pose(Vector3.Lerp(_free.position, pos, 0.5f),
                             _handRot[i] * Quaternion.Inverse(_grabHandRot0) * _grabRot0);
            var placed = _grab.Constrain != null ? _grab.Constrain(_free) : _free;
            _grab.target.SetPositionAndRotation(placed.position, placed.rotation);
            return;
        }
        _grab.target.position = Vector3.Lerp(_grab.target.position, pos, 0.5f);
        if (head != null)
        {
            // Face him, tilt included, like the Quest's own windows: put a panel up above eye level
            // and it leans down toward him (Jack, 2026-10-11: "if i put the card above the horizon i
            // want to rotate it down towards me"). It used to turn only side to side.
            var toPanel = _grab.target.position - head.position;
            if (toPanel.sqrMagnitude > 0.0001f)
                _grab.target.rotation = Quaternion.LookRotation(toPanel.normalized, Vector3.up);
        }
    }

    void EndGrab()
    {
        if (_grab == null) return;
        var g = _grab;
        _grab = null;
        _grabBy = -1;
        _grab2By = -1;
        _direct = false;
        if (g.target == null) return;
        var now = head != null ? Vector3.Distance(head.position, g.target.position) : 0f;
        Debug.Log($"[Jarvis] planted {g.target.name} at {now:0.00} m (grabbed at {_grabStartDist:0.00} m along the ray)");
        g.Planted();
    }

    // --- touch: things within reach ---------------------------------------------------------

    /// This hand is near something: grab it directly, keep holding it, or just stay out of the
    /// ray's way while the fingertip pokes. False when there's nothing within reach.
    bool NearField(int i, OVRSkeleton skeleton, bool grabInput, Vector3 point)
    {
        var wasGrab = _grabInput[i];
        _grabInput[i] = grabInput;
        if (_direct && (_grabBy == i || _grab2By == i))
        {
            if (!grabInput)
                ReleaseHand(i);
            else if (_grabBy == i)
                DirectDrag();
            return true;
        }
        var near = NearestGrabbable(point, NearGrab, out var touchPoint);
        var fingertip = skeleton != null && Tip(skeleton, false, out var tip) ? tip : point;
        var close = near != null
                    || Physics.CheckSphere(point, NearZone, 1 << Ui.Layer, QueryTriggerInteraction.Collide)
                    || Physics.CheckSphere(fingertip, NearZone, 1 << Ui.Layer, QueryTriggerInteraction.Collide);
        if (!close) return false;
        if (grabInput && !wasGrab && near != null)
        {
            if (_direct && _grab == near && _grabBy != i && _grab2By < 0) BeginTwoHand(i);
            else if (_grab == null) BeginDirectGrab(i, near);
        }
        // A small mark where a pinch would take hold, so he can see it's in reach.
        var dot = _dots[i];
        dot.gameObject.SetActive(near != null && _grab == null);
        if (near != null && head != null)
        {
            dot.position = touchPoint;
            dot.rotation = Quaternion.LookRotation(touchPoint - head.position);
            dot.localScale = Vector3.one * 0.01f;
        }
        return true;
    }

    void HideRay(int i)
    {
        _rays[i].positionCount = 0;
        if (_hover[i] != null)
        {
            _hover[i].SetHover(false);
            _hover[i] = null;
        }
        if (_surfaceHover[i] != null)
        {
            _surfaceHover[i].Exit();
            _surfaceHover[i] = null;
        }
    }

    /// The grabbable thing nearest this point, if within `reach` of its surface.
    static Grabbable NearestGrabbable(Vector3 point, float reach, out Vector3 touchPoint)
    {
        Grabbable best = null;
        var bestDist = float.MaxValue;
        touchPoint = point;
        foreach (var c in Physics.OverlapSphere(point, reach, 1 << Ui.Layer, QueryTriggerInteraction.Collide))
        {
            var g = c.GetComponent<Grabbable>();
            if (g == null || g.target == null) continue;
            var on = c.ClosestPoint(point);
            var d = Vector3.Distance(on, point);
            if (d < bestDist)
            {
                bestDist = d;
                best = g;
                touchPoint = on;
            }
        }
        return best;
    }

    void BeginDirectGrab(int i, Grabbable g)
    {
        _grab = g;
        _grabBy = i;
        _grab2By = -1;
        _direct = true;
        var rot = _handRot[i];
        _dOffPos = Quaternion.Inverse(rot) * (g.target.position - _grabPoint[i]);
        _dOffRot = Quaternion.Inverse(rot) * g.target.rotation;
        _free = new Pose(g.target.position, g.target.rotation);
        Debug.Log($"[Jarvis] {Sources[i]} took hold of {g.target.name}");
        g.Grabbed();
    }

    void BeginTwoHand(int i)
    {
        _grab2By = i;
        var a = _grabPoint[_grabBy];
        var b = _grabPoint[i];
        _two0Vec = b - a;
        _two0Mid = (a + b) * 0.5f;
        _two0Pos = _grab.target.position;
        _two0Rot = _grab.target.rotation;
        _two0Scale = _grab.target.localScale;
        Debug.Log($"[Jarvis] both hands on {_grab.target.name}");
    }

    /// One hand: the thing moves and turns exactly with the hand. Two hands: it turns with the line
    /// between them and (if it can) grows or shrinks with their spread.
    void DirectDrag()
    {
        if (_grab == null || _grab.target == null)
        {
            EndGrab();
            return;
        }
        Pose want;
        var a = _grabPoint[_grabBy];
        if (_grab2By >= 0)
        {
            var b = _grabPoint[_grab2By];
            var v = b - a;
            var mid = (a + b) * 0.5f;
            var turn = Quaternion.FromToRotation(_two0Vec, v);
            var s = 1f;
            if (_grab.scalable)
            {
                s = Mathf.Clamp(v.magnitude / Mathf.Max(0.02f, _two0Vec.magnitude), 0.3f, 3f);
                _grab.target.localScale = _two0Scale * s;
            }
            want = new Pose(mid + turn * ((_two0Pos - _two0Mid) * s), turn * _two0Rot);
        }
        else
        {
            var rot = _handRot[_grabBy];
            want = new Pose(a + rot * _dOffPos, rot * _dOffRot);
        }
        // A touch of smoothing takes the jitter out of hand tracking without making it feel slow.
        _free = new Pose(Vector3.Lerp(_free.position, want.position, 0.6f), Quaternion.Slerp(_free.rotation, want.rotation, 0.6f));
        var placed = _grab.Constrain != null ? _grab.Constrain(_free) : _free;
        _grab.target.SetPositionAndRotation(placed.position, placed.rotation);
    }

    /// A hand let go of a direct grab: the other hand carries on if it's holding it too.
    void ReleaseHand(int i)
    {
        if (!_direct || _grab == null)
        {
            EndGrab();
            return;
        }
        if (i == _grab2By)
            _grab2By = -1;
        else if (i == _grabBy && _grab2By >= 0)
        {
            _grabBy = _grab2By;
            _grab2By = -1;
        }
        else
        {
            EndGrab();
            return;
        }
        // Re-take hold with the remaining hand from where the thing is now -- no jump.
        var rot = _handRot[_grabBy];
        _dOffPos = Quaternion.Inverse(rot) * (_grab.target.position - _grabPoint[_grabBy]);
        _dOffRot = Quaternion.Inverse(rot) * _grab.target.rotation;
    }

    /// Metres the panel moves per metre the hand reaches out or pulls back.
    const float PushGain = 4f;

    /// How far out in front of you a hand is (horizontally) -- for push/pull while dragging.
    float Reach(Vector3 handPoint) => head == null ? 0f : Vector3.ProjectOnPlane(handPoint - head.position, Vector3.up).magnitude;

    // --- fingertips ---------------------------------------------------------------------------

    Vector3 PinchPoint(bool right, OVRHand hand)
    {
        var skeleton = right ? rightSkeleton : leftSkeleton;
        if (Tip(skeleton, true, out var thumb) && Tip(skeleton, false, out var index))
            return (thumb + index) * 0.5f;
        return hand.transform.position;     // the tracked hand; the pointer pose origin is smoothed
    }

    public static bool Tip(OVRSkeleton skeleton, bool thumb, out Vector3 position)
    {
        position = default;
        if (skeleton == null || !skeleton.IsInitialized || !skeleton.IsDataValid || skeleton.Bones == null) return false;
        var want = thumb
            ? new[] { OVRSkeleton.BoneId.XRHand_ThumbTip, OVRSkeleton.BoneId.Hand_ThumbTip }
            : new[] { OVRSkeleton.BoneId.XRHand_IndexTip, OVRSkeleton.BoneId.Hand_IndexTip };
        foreach (var bone in skeleton.Bones)
        {
            if (bone?.Transform == null) continue;
            if (bone.Id == want[0] || bone.Id == want[1])
            {
                position = bone.Transform.position;
                return true;
            }
        }
        return false;
    }

    // Where each fingertip last was while touching no button (left, right).
    readonly Vector3?[] _lastFree = new Vector3?[2];
    // The button each fingertip is coming at (lit up).
    readonly UiButton[] _pokeHover = new UiButton[2];

    void Poke()
    {
        _pokeCooldown -= Time.deltaTime;
        UiButton touching = null;
        var hands = new[] { (leftSkeleton, leftHand), (rightSkeleton, rightHand) };
        for (var i = 0; i < hands.Length; i++)
        {
            var (skeleton, hand) = hands[i];
            // Pokes only from a hand the headset is sure of: an untracked or controller-driven
            // hand can sit anywhere, and pressed buttons on its own.
            if (hand == null || !hand.IsTracked || !hand.IsDataHighConfidence || !Tip(skeleton, false, out var tip))
            {
                _lastFree[i] = null;
                if (_pokeHover[i] != null)
                {
                    _pokeHover[i].SetHover(false);
                    _pokeHover[i] = null;
                }
                continue;
            }
            UiButton hit = null;
            foreach (var h in Physics.OverlapSphere(tip, 0.009f, 1 << Ui.Layer, QueryTriggerInteraction.Collide))
            {
                var b = h.GetComponent<UiButton>();
                if (b != null) hit = b;
            }
            // A button lights up as the fingertip comes at it from the front (within 3 cm), so he can
            // see which one he's about to press before he touches it.
            UiButton approaching = hit;
            if (approaching == null)
            {
                var bestGap = float.MaxValue;
                foreach (var h in Physics.OverlapSphere(tip, 0.03f, 1 << Ui.Layer, QueryTriggerInteraction.Collide))
                {
                    var b = h.GetComponent<UiButton>();
                    if (b == null) continue;
                    var local = b.transform.InverseTransformPoint(tip);
                    if (local.z > 0f || Mathf.Abs(local.x) > 0.55f || Mathf.Abs(local.y) > 0.6f) continue;
                    var gap = -local.z;
                    if (gap < bestGap)
                    {
                        bestGap = gap;
                        approaching = b;
                    }
                }
            }
            if (_pokeHover[i] != approaching)
            {
                if (_pokeHover[i] != null && _pokeHover[i] != _hover[i] && _pokeHover[i] != _hover[i + 2]) _pokeHover[i].SetHover(false);
                approaching?.SetHover(true);
                _pokeHover[i] = approaching;
            }
            if (hit == null)
            {
                _lastFree[i] = tip;
                continue;
            }
            // A press is a push from the front, like a real button. A hand that sweeps into one from
            // the side, below or behind is just moving past -- Jack talking with his hands kept
            // "pressing" Look on the dock, and each phantom "What am I looking at?" cut off the
            // answer to what he'd actually said (2026-10-11).
            var accept = hit.relaxedPoke ? hit.transform.InverseTransformPoint(tip).z < 0.004f : FromFront(hit, _lastFree[i]);
            if (hit != _poked && !accept)
            {
                if (Time.time >= _nextSideLog)
                {
                    Debug.Log($"[Jarvis] ignored a brush past {hit.name} (not pushed from the front)");
                    _nextSideLog = Time.time + 2f;
                }
                continue;
            }
            touching = hit;
        }
        // Buttons work even while desk drawing has the pinches: a stray Draw desk once left him with
        // nothing responding (2026-10-13). Pressing Draw desk again cancels the drawing.
        if (touching != null && touching != _poked && _pokeCooldown <= 0f)
        {
            // Something you can also pick up (the orb): reaching in to pinch it, the fingertip gets
            // there before the pinch does, so a touch can't be a press yet. It's a tap if the finger
            // comes away again soon without having taken hold of it.
            if (touching.GetComponent<Grabbable>() != null)
            {
                _tapCandidate = touching;
                _tapStart = Time.time;
                _tapGrabbed = false;
            }
            else
            {
                Debug.Log($"[Jarvis] fingertip pressed {touching.name}");
                touching.Press();
                _pokeCooldown = 0.4f;
            }
        }
        if (_tapCandidate != null)
        {
            if (_grab != null && _grab.gameObject == _tapCandidate.gameObject) _tapGrabbed = true;
            if (touching != _tapCandidate)
            {
                if (!_tapGrabbed && Time.time - _tapStart < TapMax)
                {
                    Debug.Log($"[Jarvis] fingertip tapped {_tapCandidate.name}");
                    _tapCandidate.Press();
                    _pokeCooldown = 0.4f;
                }
                _tapCandidate = null;
            }
        }
        _poked = touching;
    }

    const float TapMax = 0.8f;
    UiButton _tapCandidate;
    float _tapStart;
    bool _tapGrabbed;
    float _nextSideLog;

    /// Did the fingertip come at this button from in front of its face? (Quads face the viewer
    /// along their local -z; x and y run -0.5..0.5 across the button.)
    static bool FromFront(UiButton b, Vector3? from)
    {
        if (!from.HasValue) return false;
        var local = b.transform.InverseTransformPoint(from.Value);
        return local.z < -0.002f && Mathf.Abs(local.x) < 0.75f && Mathf.Abs(local.y) < 0.9f;
    }
}
