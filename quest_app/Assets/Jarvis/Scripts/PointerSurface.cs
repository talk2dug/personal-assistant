// A flat surface your pointer works ON rather than clicks once -- the desktop screen. HandInput
// reports where on it you're pointing (0..1 across, 0..1 up), and pinch down / up, including
// while dragging off its edge.
using System;
using UnityEngine;

public class PointerSurface : MonoBehaviour
{
    public event Action<Vector2> OnHover;
    public event Action<Vector2> OnDown;
    public event Action<Vector2> OnUp;
    public event Action OnExit;

    /// Where a world point lands on this (unit) quad, (0,0) bottom-left.
    public Vector2 UV(Vector3 world)
    {
        var l = transform.InverseTransformPoint(world);
        return new Vector2(Mathf.Clamp01(l.x + 0.5f), Mathf.Clamp01(l.y + 0.5f));
    }

    /// Where a ray crosses this surface's plane (for drags that leave the edge).
    public bool Project(Ray ray, out Vector2 uv)
    {
        uv = default;
        var n = transform.forward;
        var denom = Vector3.Dot(ray.direction, n);
        if (Mathf.Abs(denom) < 1e-4f) return false;
        var t = Vector3.Dot(transform.position - ray.origin, n) / denom;
        if (t < 0f) return false;
        uv = UV(ray.origin + ray.direction * t);
        return true;
    }

    public void Hover(Vector2 uv) => OnHover?.Invoke(uv);
    public void Down(Vector2 uv) => OnDown?.Invoke(uv);
    public void Up(Vector2 uv) => OnUp?.Invoke(uv);
    public void Exit() => OnExit?.Invoke();
}
