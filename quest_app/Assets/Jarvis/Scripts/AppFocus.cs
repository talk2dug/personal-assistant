// Taking the hands back from an app window (Prime Video, Netflix, YouTube in the browser...) by itself.
//
// SWITCHED OFF 2026-10-11 (Enabled = false). It doesn't work and can't from inside an immersive app:
// moveTaskToFront gives Jarvis the window and an "input focus acquired", but while an app window is open
// over Jarvis the headset keeps hand tracking from it -- MemoryBroker logged "HAND_TRACKER: client
// com.swayze.jarvis does not have access (app ops or VR focus)" ~230 times in two minutes, the hand
// readings froze, and controller presses never arrived either. All the take-back did was pull the hands
// off Prime without giving Jarvis any. Kept for the record and the focus logging; the way to work next
// to a streaming app is a window of its own (see the Quest note's "Next updates").
//
// The headset gives the hands to one thing at a time, and an app opened over Jarvis takes them. Jack
// (2026-10-11): "make him take control again once i havent clicked in the media player for a couple
// seconds... I want the ability to start a show or a movie and just continue to work... opening the
// media selecting something, putting it a location on a wall and then just go back to work."
//
// Jarvis can't see clicks inside another app, so "gone back to work" is read from what it can see:
// something is playing (system audio that isn't Jarvis talking), and his head has rested on one of
// Jarvis's own panels -- the desktop, the board, the canvas -- for DwellSeconds. Carrying the window to
// a wall doesn't count (no Jarvis panel there), nor does browsing before anything plays. "Back to
// Jarvis" still works by voice, and every take-back is logged with why.
//
// If the app takes the hands straight back (within RevertSeconds), he's still using it -- the
// headset hands an app window back its focus while his hand is on it. Then Jarvis waits for him to
// look away from its panels and back, and dwells longer, rather than tugging every few seconds
// (2026-10-11, moving the Prime window past the desktop: back and forth every 5 s).
using System;
using UnityEngine;

public class AppFocus : MonoBehaviour
{
    public Transform head;
    public Func<bool> JarvisTalking = () => false;

    const float DwellSeconds = 2f;       // looking at Jarvis's panels this long, with something playing
    const float RevertSeconds = 1.5f;    // the app taking them back this fast means he's using it
    const float AfterRevertDwell = 3.5f;
    const float LookAwaySeconds = 1f;
    const float SettleSeconds = 3f;      // after losing the hands, before any of this applies
    const float RayLength = 8f;

    static AppFocus _instance;
    bool _watching;                      // an app Jarvis opened is (or was) up this session
    bool _hasFocus = true;
    float _lostAt, _lookingSince = -1f, _playingSince = -1f, _nextAudioCheck;
    float _reclaimedAt = -100f, _awaySince = -1f;
    bool _reverted, _needLookAway;
    bool _playing;
    AndroidJavaObject _audio;

    /// An app Jarvis just opened will take the hands; watch for him going back to work.
    public static bool Enabled = false;

    public static void Watch()
    {
        if (_instance == null || !Enabled) return;
        _instance._watching = true;
        Debug.Log("[Jarvis] watching for the hands to come back");
    }

    void Awake() => _instance = this;

    void OnEnable()
    {
        OVRManager.InputFocusAcquired += Acquired;
        OVRManager.InputFocusLost += Lost;
    }

    void OnDisable()
    {
        OVRManager.InputFocusAcquired -= Acquired;
        OVRManager.InputFocusLost -= Lost;
    }

    void Acquired()
    {
        _hasFocus = true;
        Debug.Log("[Jarvis] input focus: acquired");
    }

    void Lost()
    {
        _hasFocus = false;
        _lostAt = Time.unscaledTime;
        _lookingSince = -1f;
        if (_lostAt - _reclaimedAt < RevertSeconds)
        {
            _reverted = _needLookAway = true;
            _awaySince = -1f;
            Debug.Log("[Jarvis] input focus: lost straight back to the app -- he's using it; waiting for him to look away");
        }
        else Debug.Log("[Jarvis] input focus: lost");
    }

    void Update()
    {
        var now = Time.unscaledTime;
        if (_hasFocus && _reverted && now - _reclaimedAt > 5f) _reverted = false;   // that one stuck
        if (_hasFocus || !_watching || head == null) return;
        UpdatePlaying(now);
        var atJarvis = LookingAtJarvis(out var what);
        if (_needLookAway)
        {
            _lookingSince = -1f;
            if (atJarvis) _awaySince = -1f;
            else if (_awaySince < 0f) _awaySince = now;
            else if (now - _awaySince >= LookAwaySeconds) _needLookAway = false;
            return;
        }
        if (!atJarvis || !_playing || now - _lostAt < SettleSeconds)
        {
            _lookingSince = -1f;
            return;
        }
        if (_lookingSince < 0f) _lookingSince = now;
        var dwell = _reverted ? AfterRevertDwell : DwellSeconds;
        if (now - _lookingSince < dwell) return;
        Debug.Log($"[Jarvis] taking the hands back: playing for {now - _playingSince:0}s, looked at {what} for {dwell:0.#}s");
        _lookingSince = -1f;
        _lostAt = _reclaimedAt = now;
        MediaView.TakeFocus();
    }

    bool LookingAtJarvis(out string what)
    {
        what = null;
        if (!Physics.Raycast(head.position, head.forward, out var hit, RayLength, 1 << Ui.Layer, QueryTriggerInteraction.Collide))
            return false;
        // The orb floats near him wherever he looks; it doesn't say he's back at work.
        if (hit.collider.GetComponentInParent<JarvisOrb>() != null) return false;
        what = hit.collider.transform.root.name;
        return true;
    }

    // Something playing out loud that isn't Jarvis himself: AudioManager.isMusicActive covers every
    // app's media audio, no permission needed. Checked twice a second.
    void UpdatePlaying(float now)
    {
        if (now < _nextAudioCheck) return;
        _nextAudioCheck = now + 0.5f;
        var active = false;
#if UNITY_ANDROID && !UNITY_EDITOR
        try
        {
            if (_audio == null)
                using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
                using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
                    _audio = activity.Call<AndroidJavaObject>("getSystemService", "audio");
            active = _audio.Call<bool>("isMusicActive") && !JarvisTalking();
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] couldn't check for playing media: " + e.Message);
        }
#endif
        if (active && !_playing) _playingSince = now;
        _playing = active;
    }

    /// Pause or play whatever app is playing, without its window needing the hands: a media key goes
    /// to the active media session (Prime Video, Netflix, the browser's video).
    public static void MediaKey(bool play)
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        try
        {
            using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
            using (var audio = activity.Call<AndroidJavaObject>("getSystemService", "audio"))
            {
                var code = play ? 126 : 127;                 // KEYCODE_MEDIA_PLAY / KEYCODE_MEDIA_PAUSE
                foreach (var action in new[] { 0, 1 })       // ACTION_DOWN, ACTION_UP
                    using (var key = new AndroidJavaObject("android.view.KeyEvent", action, code))
                        audio.Call("dispatchMediaKeyEvent", key);
            }
            Debug.Log("[Jarvis] media key: " + (play ? "play" : "pause"));
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] media key failed: " + e.Message);
        }
#endif
    }
}
