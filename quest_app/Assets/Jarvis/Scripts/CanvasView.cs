// The canvas: a big floating frame showing what Jarvis has been making -- the newest images
// from his generation pipeline (/api/headset/canvas). Page with ‹ ›; it sits above the desk,
// or in front of you without one. "Show me the canvas" / "hide the canvas", or the strip button.
//
// Live (2026-10-11): ask Jarvis to make a picture and it renders onto this as it happens -- the
// canvas opens by itself with "Rendering…", and the picture replaces it the moment it's saved
// (/api/headset/canvas/status, renders made with generate_media(canvas=true) only; the store's art
// pipeline never pops up here). "Again" renders another take of the same prompt.
using System;
using System.Collections;
using System.Globalization;
using System.Text;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class CanvasView : MonoBehaviour
{
    public Transform head;
    public DeskBoard board;
    public Material imageMaterial;                 // Unlit/Texture, from the scene

    /// Base URL and token come from JarvisApp.
    public Func<string> Http, Token;
    public Action<string> TalkAbout;

    public bool Visible => _root != null;

    Transform _root;
    Renderer _image;
    TextMesh _caption, _banner;
    JArray _images;
    int _index;
    Texture2D _texture;
    Pose? _planted;
    int _lastLanded = -1, _lastFailed = -1;        // render jobs already shown (-1: not polled yet)
    bool _polled;
    const float FrameW = 0.62f, FrameH = 0.46f;

    public void Toggle()
    {
        if (Visible) Hide();
        else Show();
    }

    public void Show() => Build(true);

    void Build(bool loadNewest)
    {
        Hide();
        _root = new GameObject("Canvas").transform;
        Vector3 pos;
        if (board != null && board.Visible) pos = board.CanvasSpot;
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            pos = head.position + flat * 0.9f + Vector3.up * 0.05f;
        }
        _root.position = pos;
        _root.rotation = Quaternion.LookRotation(Vector3.ProjectOnPlane(pos - head.position, Vector3.up), Vector3.up);
        if (_planted.HasValue)
        {
            _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        }

        var frame = Ui.Quad(_root, "frame", Vector3.zero, new Vector2(FrameW + 0.03f, FrameH + 0.1f), Ui.Bg, order: 0);
        Ui.MakeGrabbable(frame, _root).OnPlanted += g => _planted = new Pose(_root.position, _root.rotation);
        Ui.Quad(_root, "edge", new Vector3(0f, (FrameH + 0.1f) * 0.5f - 0.002f, -0.0005f), new Vector2(FrameW + 0.03f, 0.004f), Ui.Accent);
        var img = GameObject.CreatePrimitive(PrimitiveType.Quad);
        img.name = "image";
        Destroy(img.GetComponent<Collider>());
        img.transform.SetParent(_root, false);
        img.transform.localPosition = new Vector3(0f, 0.02f, -0.002f);
        img.transform.localScale = new Vector3(FrameW, FrameH, 1f);
        _image = img.GetComponent<Renderer>();
        _image.sharedMaterial = imageMaterial;
        _image.sortingOrder = 1;
        _image.enabled = false;                    // a blank white quad until a picture arrives
        _banner = Ui.Label(_root, "", new Vector3(-FrameW * 0.5f, (FrameH + 0.1f) * 0.5f + 0.03f, -0.003f), 0.015f, Ui.Accent);
        _caption = Ui.Label(_root, loadNewest ? "Loading what I've been making…" : "",
                            new Vector3(-FrameW * 0.5f + 0.06f, -FrameH * 0.5f - 0.012f, -0.003f), 0.013f, Ui.Dim);
        var y = -FrameH * 0.5f - 0.024f;
        Ui.Button(_root, "‹", new Vector3(-FrameW * 0.5f + 0.022f, y, -0.003f), new Vector2(0.036f, 0.036f), () => Step(-1), Ui.BgLight, 0.03f);
        Ui.Button(_root, "Again", new Vector3(FrameW * 0.5f - 0.17f, y, -0.003f), new Vector2(0.07f, 0.036f), Again, Ui.BgLight, 0.016f);
        Ui.Button(_root, "›", new Vector3(FrameW * 0.5f - 0.1f, y, -0.003f), new Vector2(0.036f, 0.036f), () => Step(1), Ui.BgLight, 0.03f);
        Ui.Button(_root, "×", new Vector3(FrameW * 0.5f - 0.04f, y, -0.003f), new Vector2(0.036f, 0.036f), Hide, Ui.BgLight, 0.026f);
        if (loadNewest) StartCoroutine(Load());
    }

    public void Hide()
    {
        if (_root != null) Destroy(_root.gameObject);
        _root = null;
        if (_texture != null) Destroy(_texture);
        _texture = null;
    }

    UnityWebRequest Request(string path, string method = "GET", string json = null)
    {
        var req = new UnityWebRequest(Http() + path, method) { downloadHandler = new DownloadHandlerBuffer(), timeout = 20 };
        if (json != null)
        {
            req.uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(json));
            req.SetRequestHeader("Content-Type", "application/json");
        }
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        return req;
    }

    IEnumerator Load()
    {
        var req = Request("/api/headset/canvas?limit=24");
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
        {
            if (_caption != null) _caption.text = "Couldn't reach Jarvis for the canvas.";
            yield break;
        }
        _images = JObject.Parse(req.downloadHandler.text)["images"] as JArray;
        _index = 0;
        if (_images == null || _images.Count == 0)
        {
            if (_caption != null) _caption.text = "Nothing made yet.";
            yield break;
        }
        yield return ShowImage();
    }

    void Step(int delta)
    {
        if (_images == null)
        {
            StartCoroutine(Load());               // a render landed since: the list has it now
            return;
        }
        if (_images.Count == 0) return;
        _index = (_index + delta + _images.Count) % _images.Count;
        StartCoroutine(ShowImage());
    }

    IEnumerator ShowImage()
    {
        var item = _images[_index];
        if (_caption != null) _caption.text = $"{_index + 1} / {_images.Count}   loading…";
        var ok = false;
        yield return Picture((string)item["path"], r => ok = r);
        if (_root == null) yield break;
        if (!ok)
        {
            _caption.text = $"{_index + 1} / {_images.Count}   couldn't load {Ui.Clip((string)item["name"], 30)}";
            yield break;
        }
        var when = DateTime.TryParse((string)item["when"], CultureInfo.InvariantCulture, DateTimeStyles.None, out var t)
            ? t.ToString("MMM d, h:mm tt", CultureInfo.InvariantCulture) : "";
        _caption.text = $"{_index + 1} / {_images.Count}   {Ui.Clip((string)item["name"], 32)}   <color={Ui.Hex(Ui.Dim)}>{when}</color>";
    }

    /// Load one image into the frame, fitted to it.
    IEnumerator Picture(string path, Action<bool> done)
    {
        var url = Http() + "/api/headset/canvas/image?max_px=1280&path=" + UnityWebRequest.EscapeURL(path);
        var req = UnityWebRequestTexture.GetTexture(url, false);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 30;
        yield return req.SendWebRequest();
        if (_root == null || req.result != UnityWebRequest.Result.Success)
        {
            done(false);
            yield break;
        }
        if (_texture != null) Destroy(_texture);
        _texture = DownloadHandlerTexture.GetContent(req);
        var mpb = new MaterialPropertyBlock();
        mpb.SetTexture("_MainTex", _texture);
        _image.SetPropertyBlock(mpb);
        // Fit inside the frame, keeping the picture's shape.
        var aspect = (float)_texture.width / Mathf.Max(1, _texture.height);
        var w = FrameW;
        var h = w / aspect;
        if (h > FrameH)
        {
            h = FrameH;
            w = h * aspect;
        }
        _image.transform.localScale = new Vector3(w, h, 1f);
        _image.enabled = true;
        done(true);
    }

    // --- renders as they happen ---------------------------------------------------------------

    IEnumerator Start()
    {
        while (true)
        {
            yield return new WaitForSecondsRealtime(2f);
            if (Http == null || Token == null || string.IsNullOrEmpty(Token())) continue;
            var req = Request("/api/headset/canvas/status");
            yield return req.SendWebRequest();
            if (req.result != UnityWebRequest.Result.Success) continue;
            JObject status;
            try { status = JObject.Parse(req.downloadHandler.text); }
            catch (Exception) { continue; }
            var latest = status["latest"] as JObject;
            var failed = status["failed"] as JObject;
            var latestId = latest != null ? (int)latest["id"] : 0;
            var failedId = failed != null ? (int)failed["id"] : 0;
            if (!_polled)
            {
                // What's already there isn't news: only renders from now on open the canvas.
                _polled = true;
                _lastLanded = latestId;
                _lastFailed = failedId;
                continue;
            }
            var rendering = status["rendering"] as JArray;
            if (rendering != null && rendering.Count > 0)
            {
                var r = rendering[rendering.Count - 1];
                if (!Visible) Build(false);
                var secs = r["seconds"]?.Type == JTokenType.Integer ? $" · {(int)r["seconds"]} s" : "";
                var queued = (string)r["status"] == "queued" ? "Waiting for simrig" : "Rendering";
                _banner.text = $"{queued}: {Ui.Clip((string)r["prompt"], 60)}{secs}";
            }
            else if (Visible && _banner != null && _banner.text.StartsWith("Render")) _banner.text = "";
            if (latestId > _lastLanded)
            {
                _lastLanded = latestId;
                if (!Visible) Build(false);
                _banner.text = "New: " + Ui.Clip((string)latest["prompt"], 64);
                Debug.Log("[Jarvis] canvas: a render landed");
                yield return Picture((string)latest["path"], ok =>
                {
                    if (_caption != null) _caption.text = ok ? "Again for another take" : "Couldn't load the new picture.";
                });
                _images = null;                     // paging reloads the list, now including it
            }
            if (failedId > _lastFailed)
            {
                _lastFailed = failedId;
                if (Visible) _banner.text = "That render failed: " + Ui.Clip((string)failed["error"], 60);
            }
        }
    }

    void Again()
    {
        if (_lastLanded <= 0) return;
        StartCoroutine(AgainRequest(_lastLanded));
    }

    IEnumerator AgainRequest(int jobId)
    {
        var req = Request("/api/headset/canvas/again", "POST", "{\"job_id\":" + jobId + "}");
        yield return req.SendWebRequest();
        if (_banner != null)
            _banner.text = req.result == UnityWebRequest.Result.Success ? "Another take on its way…" : "Couldn't ask for another take.";
    }
}
