// A live camera in the headset: any Jarvis camera's stream (/api/headset/cameras/{key}/stream --
// multipart MJPEG; Jarvis transcodes RTSP cameras to it). Frames are cut out of the byte stream by
// their JPEG start/end markers and the newest one is shown; older ones are dropped, never queued.
// Head-locked by default (the gimbal's camera: he looks around THROUGH it, so it has to stay in front
// of his eyes as he turns).
using System;
using UnityEngine;
using UnityEngine.Networking;

public class MjpegView : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;
    public bool headLocked = true;
    public float distance = 1.4f, width = 1.1f;

    public bool Visible => _root != null;

    Transform _root;
    Renderer _quad;
    TextMesh _label;
    Texture2D _tex;
    UnityWebRequest _req;
    FrameCutter _cutter;
    string _key, _title;
    float _retryAt, _lastFrameAt;
    int _frames;

    public void Open(string cameraKey, string title = null)
    {
        if (string.IsNullOrEmpty(cameraKey))
        {
            Close();
            return;
        }
        if (Visible && cameraKey == _key) return;
        Close();
        _key = cameraKey;
        _title = title ?? cameraKey;
        Build();
        Connect();
    }

    public void Close()
    {
        Stop();
        if (_root != null) Destroy(_root.gameObject);
        _root = null;
        _key = null;
        if (_tex != null) Destroy(_tex);
        _tex = null;
    }

    void Build()
    {
        _root = new GameObject("CameraView").transform;
        var quad = GameObject.CreatePrimitive(PrimitiveType.Quad);
        quad.name = "frame";
        Destroy(quad.GetComponent<Collider>());
        quad.transform.SetParent(_root, false);
        quad.transform.localScale = new Vector3(width, width * 9f / 16f, 1f);
        _quad = quad.GetComponent<Renderer>();
        _quad.sharedMaterial = Ui.VideoMat;                    // Unlit/Texture
        _quad.enabled = false;
        _label = Ui.Label(_root, _title + "  · connecting…", new Vector3(-width * 0.5f, width * 9f / 32f + 0.03f, -0.002f),
                          0.018f, Ui.Dim);
        Place();
    }

    void Connect()
    {
        Stop();
        _cutter = new FrameCutter();
        _req = new UnityWebRequest($"{Http()}/api/headset/cameras/{UnityWebRequest.EscapeURL(_key)}/stream", "GET",
                                   _cutter, null);
        _req.SetRequestHeader("Authorization", "Bearer " + Token());
        _req.SendWebRequest();                                  // streams for as long as it's open
    }

    void Stop()
    {
        if (_req != null)
        {
            try { _req.Abort(); } catch (Exception) { }
            _req.Dispose();
        }
        _req = null;
        _cutter = null;
    }

    void Update()
    {
        if (_root == null) return;
        var frame = _cutter?.Take();
        if (frame != null)
        {
            if (_tex == null) _tex = new Texture2D(2, 2, TextureFormat.RGB24, false);
            if (_tex.LoadImage(frame, false))
            {
                var mpb = new MaterialPropertyBlock();
                mpb.SetTexture("_MainTex", _tex);
                _quad.SetPropertyBlock(mpb);
                var h = width * _tex.height / Mathf.Max(1f, _tex.width);
                _quad.transform.localScale = new Vector3(width, h, 1f);
                _label.transform.localPosition = new Vector3(-width * 0.5f, h * 0.5f + 0.03f, -0.002f);
                _quad.enabled = true;
                _frames++;
                _lastFrameAt = Time.time;
                if (_frames == 1) _label.text = _title;
            }
        }
        // The stream ended (camera or Pi restarted): try again every few seconds.
        if (_req != null && _req.isDone && Time.time >= _retryAt)
        {
            _label.text = _title + "  · reconnecting…";
            _retryAt = Time.time + 3f;
            Connect();
        }
        else if (_frames > 0 && Time.time - _lastFrameAt > 3f)
        {
            _label.text = _title + "  · no picture";
        }
    }

    void LateUpdate()
    {
        if (_root != null && headLocked) Place();
    }

    void Place()
    {
        if (head == null) return;
        _root.SetPositionAndRotation(head.position + head.forward * distance, Quaternion.LookRotation(head.forward, head.up));
    }

    void OnDestroy() => Close();

    /// Cuts complete JPEGs (FF D8 ... FF D9) out of the multipart stream as it arrives, on Unity's
    /// download thread, keeping only the newest.
    class FrameCutter : DownloadHandlerScript
    {
        readonly object _lock = new object();
        byte[] _buf = new byte[1 << 20];
        int _len;
        byte[] _latest;

        public FrameCutter() : base(new byte[64 * 1024]) { }

        public byte[] Take()
        {
            lock (_lock)
            {
                var f = _latest;
                _latest = null;
                return f;
            }
        }

        protected override bool ReceiveData(byte[] data, int dataLength)
        {
            if (data == null || dataLength <= 0) return true;
            if (_len + dataLength > _buf.Length)
            {
                if (_buf.Length >= 8 << 20) _len = 0;          // junk with no frame end in sight: start over
                else Array.Resize(ref _buf, Math.Max(_buf.Length * 2, _len + dataLength));
            }
            if (_len + dataLength > _buf.Length) return true;
            Buffer.BlockCopy(data, 0, _buf, _len, dataLength);
            _len += dataLength;
            while (true)
            {
                var start = Find(0xD8, 0);
                if (start < 0)
                {
                    // Keep a trailing 0xFF: it may be the first half of the next frame's start marker.
                    var keep = _len > 0 && _buf[_len - 1] == 0xFF ? 1 : 0;
                    if (keep == 1) _buf[0] = 0xFF;
                    _len = keep;
                    return true;
                }
                var end = Find(0xD9, start + 2);
                if (end < 0)
                {
                    if (start > 0)
                    {
                        Buffer.BlockCopy(_buf, start, _buf, 0, _len - start);
                        _len -= start;
                    }
                    return true;
                }
                var frame = new byte[end + 2 - start];
                Buffer.BlockCopy(_buf, start, frame, 0, frame.Length);
                lock (_lock) _latest = frame;
                var next = end + 2;
                Buffer.BlockCopy(_buf, next, _buf, 0, _len - next);
                _len -= next;
            }
        }

        int Find(byte second, int from)
        {
            for (var i = Math.Max(0, from); i < _len - 1; i++)
                if (_buf[i] == 0xFF && _buf[i + 1] == second) return i;
            return -1;
        }
    }
}
