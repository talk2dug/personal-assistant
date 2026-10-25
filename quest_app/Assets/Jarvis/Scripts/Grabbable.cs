// Something you can grab and plant: point at it, pinch and hold, move it where you want, let go.
// Panels, cards, the canvas. With a key, where you planted it is remembered (DeskBoard saves
// panel poses relative to the desk, so they come back with the desk).
using System;
using UnityEngine;

public class Grabbable : MonoBehaviour
{
    /// What actually moves (the whole panel, not just the collider you grabbed).
    public Transform target;
    public string key;
    public event Action<Grabbable> OnPlanted;
    public event Action<Grabbable> OnGrabbed;
    /// A 3D object (a rover part), not a panel: it turns with the hand instead of turning to face him.
    public bool followHand;
    /// Two hands on it stretch or shrink it (panels yes; rover parts no -- they're real size).
    public bool scalable = true;
    /// Called every frame of a drag with where the hand would put it; returns where it actually goes
    /// (the rover builder snaps a part's hole onto another part's hole).
    public Func<Pose, Pose> Constrain;

    public void Planted() => OnPlanted?.Invoke(this);
    public void Grabbed() => OnGrabbed?.Invoke(this);
}
