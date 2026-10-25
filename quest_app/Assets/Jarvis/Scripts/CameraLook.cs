// Jarvis's eyes: one frame from the headset's passthrough camera, only when he asks for it
// (a question like "what pins does this sensor need?"). The camera is switched on for the
// shot and off again straight after -- it never streams, and nothing is kept on the headset.
using System;
using System.Collections;
using Meta.XR;
using UnityEngine;

public class CameraLook : MonoBehaviour
{
    public PassthroughCameraAccess access;
    public int jpegQuality = 82;

    public IEnumerator Capture(Action<byte[]> done)
    {
        byte[] jpeg = null;
        if (access == null)
        {
            done(null);
            yield break;
        }
        access.enabled = true;
        var waited = 0f;
        while (!access.IsPlaying && waited < 3f)
        {
            waited += Time.unscaledDeltaTime;
            yield return null;
        }
        if (access.IsPlaying)
        {
            // A couple of frames so the exposure isn't the very first one.
            yield return null;
            yield return null;
            try
            {
                var res = access.CurrentResolution;
                var colors = access.GetColors();
                if (colors.IsCreated && colors.Length == res.x * res.y)
                {
                    var tex = new Texture2D(res.x, res.y, TextureFormat.RGBA32, false);
                    tex.SetPixelData(colors, 0);
                    tex.Apply(false, false);
                    jpeg = tex.EncodeToJPG(jpegQuality);
                    Destroy(tex);
                    Debug.Log($"[Jarvis] look: {res.x}x{res.y}, {jpeg.Length / 1024} KB");
                }
            }
            catch (Exception e)
            {
                Debug.LogWarning("[Jarvis] look failed: " + e.Message);
            }
        }
        else
        {
            Debug.LogWarning("[Jarvis] look: the camera never started (permission?)");
        }
        access.enabled = false;
        done(jpeg);
    }
}
