// A document in front of you: a PDF (manual, wiring diagram, datasheet) or a picture, one page at a
// time. Jarvis opens it ("give me the wiring diagram" -> show_document); ‹ › or "next page" /
// "previous page" / "page 4" turn pages, − + size it, grab the frame to put it where you can work
// from it. Pages are rendered on Jarvis (/api/headset/docs/...) at the size the frame needs.
using System;
using System.Collections;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class DocViewer : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;

    public bool Visible => _root != null;

    Transform _root;
    Renderer _page;
    TextMesh _title, _label;
    Texture2D _texture;
    Pose? _planted;
    string _doc;
    int _pages, _index;
    float _height = 0.62f;                         // the page's height in metres; − + change it
    int _loading;

    public void Open(JObject msg)
    {
        _doc = (string)msg["doc"];
        _pages = Mathf.Max(1, (int?)msg["pages"] ?? 1);
        _index = Mathf.Clamp((int?)msg["page"] ?? 0, 0, _pages - 1);
        if (!Visible) Build();
        _title.text = Ui.Clip((string)msg["title"] ?? "Document", 48);
        StartCoroutine(Load());
    }

    /// Fetch a document by its web address on Jarvis and open it (the dev command doc_url:).
    public IEnumerator OpenUrl(string url)
    {
        var body = new JObject { ["url"] = url }.ToString(Newtonsoft.Json.Formatting.None);
        var req = new UnityWebRequest(Http() + "/api/headset/docs/open", "POST")
        {
            uploadHandler = new UploadHandlerRaw(System.Text.Encoding.UTF8.GetBytes(body)),
            downloadHandler = new DownloadHandlerBuffer(),
            timeout = 90,
        };
        req.SetRequestHeader("Content-Type", "application/json");
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
        {
            Debug.LogWarning($"[Jarvis] document open failed: {req.responseCode} {req.downloadHandler.text}");
            yield break;
        }
        Open(JObject.Parse(req.downloadHandler.text));
    }

    public void Next() => Go(_index + 1);
    public void Previous() => Go(_index - 1);
    public void Page(int oneBased) => Go(oneBased - 1);

    void Go(int index)
    {
        if (!Visible || _doc == null) return;
        _index = Mathf.Clamp(index, 0, _pages - 1);
        StartCoroutine(Load());
    }

    void Build()
    {
        _root = new GameObject("Document").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            // A little to the right, so whatever he's looking at stays in view.
            var right = Vector3.Cross(Vector3.up, flat);
            var pos = head.position + flat * 0.6f + right * 0.25f;          // within reach, to touch its buttons
            _root.SetPositionAndRotation(pos, Quaternion.LookRotation(Vector3.ProjectOnPlane(pos - head.position, Vector3.up), Vector3.up));
        }
        Layout(0.77f);
    }

    void Layout(float aspect)
    {
        foreach (Transform c in _root) Destroy(c.gameObject);
        var h = _height;
        var w = h * aspect;
        var frame = Ui.Quad(_root, "frame", new Vector3(0f, -0.02f, 0.002f), new Vector2(w + 0.03f, h + 0.11f), Ui.Bg, order: 0);
        Ui.MakeGrabbable(frame, _root).OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);
        Ui.Quad(_root, "edge", new Vector3(0f, h * 0.5f + 0.033f, -0.0005f), new Vector2(w + 0.03f, 0.004f), Ui.Accent);
        var quad = GameObject.CreatePrimitive(PrimitiveType.Quad);
        quad.name = "page";
        Destroy(quad.GetComponent<Collider>());
        quad.transform.SetParent(_root, false);
        quad.transform.localPosition = new Vector3(0f, 0f, -0.001f);
        quad.transform.localScale = new Vector3(w, h, 1f);
        _page = quad.GetComponent<Renderer>();
        _page.sharedMaterial = Ui.VideoMat;            // Unlit/Texture
        _page.sortingOrder = 1;
        _page.enabled = _texture != null;
        if (_texture != null) Show(_texture);
        _title = Ui.Label(_root, _title != null ? _title.text : "", new Vector3(-w * 0.5f, h * 0.5f + 0.03f, -0.003f), 0.016f, Ui.Text);
        var y = -h * 0.5f - 0.04f;
        Ui.Button(_root, "‹", new Vector3(-w * 0.5f + 0.025f, y, -0.003f), new Vector2(0.045f, 0.04f), Previous, Ui.BgLight, 0.03f);
        _label = Ui.Label(_root, "", new Vector3(-w * 0.5f + 0.06f, y + 0.012f, -0.003f), 0.016f, Ui.Dim);
        Ui.Button(_root, "›", new Vector3(-w * 0.5f + 0.22f, y, -0.003f), new Vector2(0.045f, 0.04f), Next, Ui.BgLight, 0.03f);
        Ui.Button(_root, "−", new Vector3(w * 0.5f - 0.14f, y, -0.003f), new Vector2(0.04f, 0.04f), () => Resize(-0.12f), Ui.BgLight, 0.026f);
        Ui.Button(_root, "+", new Vector3(w * 0.5f - 0.09f, y, -0.003f), new Vector2(0.04f, 0.04f), () => Resize(0.12f), Ui.BgLight, 0.026f);
        Ui.Button(_root, "×", new Vector3(w * 0.5f - 0.025f, y, -0.003f), new Vector2(0.04f, 0.04f), Close, Ui.BgLight, 0.026f);
        UpdateLabel();
    }

    void Resize(float delta)
    {
        _height = Mathf.Clamp(_height + delta, 0.3f, 2f);
        Layout(_texture != null ? (float)_texture.width / Mathf.Max(1, _texture.height) : 0.77f);
    }

    void UpdateLabel()
    {
        if (_label != null) _label.text = _loading > 0 ? $"{_index + 1} / {_pages}  …" : $"{_index + 1} / {_pages}";
    }

    IEnumerator Load()
    {
        _loading++;
        UpdateLabel();
        var index = _index;
        // Sharp enough to read fine print at the frame's size: ~2600 px per metre of page height.
        var px = Mathf.Clamp(Mathf.RoundToInt(_height * 2600f * 0.77f), 900, 2400);
        var url = $"{Http()}/api/headset/docs/{_doc}/page/{index}?w={px}";
        var req = UnityWebRequestTexture.GetTexture(url, false);
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        req.timeout = 60;
        yield return req.SendWebRequest();
        _loading--;
        if (_root == null) yield break;
        if (req.result != UnityWebRequest.Result.Success)
        {
            _label.text = req.responseCode == 404 ? "This document closed -- ask again" : "Couldn't load the page";
            yield break;
        }
        if (index != _index) yield break;          // he turned on while it loaded
        if (_texture != null) Destroy(_texture);
        _texture = DownloadHandlerTexture.GetContent(req);
        var aspect = (float)_texture.width / Mathf.Max(1, _texture.height);
        Layout(aspect);
    }

    void Show(Texture2D tex)
    {
        var mpb = new MaterialPropertyBlock();
        mpb.SetTexture("_MainTex", tex);
        _page.SetPropertyBlock(mpb);
        _page.enabled = true;
    }

    public void Close()
    {
        if (_root == null) return;
        _planted = new Pose(_root.position, _root.rotation);
        Destroy(_root.gameObject);
        _root = null;
        if (_texture != null) Destroy(_texture);
        _texture = null;
        _doc = null;
    }

    /// Development: square it up to the headset's view.
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 0.9f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }
}
