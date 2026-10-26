// This PC's desktop on a big floating screen: point and pinch to click (pinch-drag drags),
// a toolbar for monitors / right-click / scroll / shortcut keys / size, the Quest keyboard for
// typing, and any Bluetooth keyboard paired to the headset types straight in too.
// Frames and input go over /api/headset/desktop, which Jarvis relays to the desktop agent
// running in Jack's Windows session (assistant/desktop_agent.py).
using System;
using System.Collections.Concurrent;
using System.IO;
using System.Net.WebSockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

public class DesktopView : MonoBehaviour
{
    public Transform head;
    public DeskBoard board;
    public Material imageMaterial;
    public Func<string> WsUrl, Token;

    public bool Visible => _root != null;

    Transform _root, _screenT;
    Renderer _screen;
    TextMesh _status;
    UiButton _rightButton, _monitorLabel;
    Texture2D _tex;
    float _width = 1.3f, _aspect = 9f / 16f;

    ClientWebSocket _ws;
    CancellationTokenSource _cts;
    readonly SemaphoreSlim _sendLock = new SemaphoreSlim(1, 1);
    readonly ConcurrentQueue<JObject> _messages = new ConcurrentQueue<JObject>();
    byte[] _frame;                                  // newest undrawn frame (swapped atomically)

    JArray _monitors;
    int _monitor;
    bool _rightClick, _pressed;
    Vector2 _lastSent = new Vector2(-1, -1), _hover = new Vector2(-1, -1);
    float _lastMove;
    TouchScreenKeyboard _kb;
    string _kbText = "";
    Pose? _planted;

    public void Toggle()
    {
        if (Visible) Hide();
        else Show();
    }

    // --- building it ------------------------------------------------------------------------

    public void Show()
    {
        if (Visible) return;
        _root = new GameObject("Desktop").transform;
        if (_planted.HasValue) _root.SetPositionAndRotation(_planted.Value.position, _planted.Value.rotation);
        else
        {
            var flat = Vector3.ProjectOnPlane(head.forward, Vector3.up).normalized;
            if (flat.sqrMagnitude < 0.01f) flat = Vector3.forward;
            var pos = head.position + flat * 1.25f + Vector3.up * 0.02f;
            _root.SetPositionAndRotation(pos, Quaternion.LookRotation(flat, Vector3.up));
        }
        Build();
        Connect();
    }

    void Build()
    {
        for (var i = _root.childCount - 1; i >= 0; i--) Destroy(_root.GetChild(i).gameObject);
        var w = _width;
        var h = w * _aspect;
        // The bezel is the handle: grab it to move the whole screen.
        var bezel = Ui.Quad(_root, "bezel", new Vector3(0f, -0.03f, 0.004f), new Vector2(w + 0.04f, h + 0.13f), Ui.Bg, order: 0);
        Ui.MakeGrabbable(bezel, _root).OnPlanted += _ => _planted = new Pose(_root.position, _root.rotation);

        var screen = GameObject.CreatePrimitive(PrimitiveType.Quad);
        screen.name = "screen";
        Destroy(screen.GetComponent<Collider>());
        screen.layer = Ui.Layer;
        _screenT = screen.transform;
        _screenT.SetParent(_root, false);
        _screenT.localScale = new Vector3(w, h, 1f);
        _screen = screen.GetComponent<Renderer>();
        _screen.sharedMaterial = imageMaterial;
        _screen.sortingOrder = 1;
        var box = screen.AddComponent<BoxCollider>();
        box.size = new Vector3(1f, 1f, 0.005f);
        var surface = screen.AddComponent<PointerSurface>();
        surface.OnHover += uv => _hover = uv;
        surface.OnExit += () => _hover = new Vector2(-1, -1);
        surface.OnDown += Down;
        surface.OnUp += Up;
        if (_tex != null) SetTexture(_tex);

        // Toolbar.
        var y = -h * 0.5f - 0.04f;
        var x = -w * 0.5f + 0.03f;
        void B(string label, Action a, float bw = 0.07f, Color? c = null)
        {
            Ui.Button(_root, label, new Vector3(x + bw * 0.5f, y, -0.003f), new Vector2(bw, 0.045f), a, c ?? Ui.BgLight, 0.017f);
            x += bw + 0.006f;
        }
        B("◀", () => StepMonitor(-1), 0.045f);
        var labelX = x;
        B("Screen", () => StepMonitor(1), 0.1f);
        _monitorLabel = _root.Find("Button Screen")?.GetComponent<UiButton>();
        B("▶", () => StepMonitor(1), 0.045f);
        B("Keyboard", OpenKeyboard, 0.11f, Ui.AccentDim);
        B("Right-click", () =>
        {
            _rightClick = !_rightClick;
            _rightButton?.SetColor(_rightClick ? Ui.Amber : Ui.BgLight);
        }, 0.11f);
        _rightButton = _root.Find("Button Right-click")?.GetComponent<UiButton>();
        B("▲", () => Wheel(240), 0.045f);
        B("▼", () => Wheel(-240), 0.045f);
        B("Esc", () => Keys("esc"));
        B("Tab", () => Keys("tab"));
        B("Copy", () => Keys("ctrl", "c"));
        B("Paste", () => Keys("ctrl", "v"));
        B("Undo", () => Keys("ctrl", "z"));
        B("Alt+Tab", () => Keys("alt", "tab"), 0.09f);
        B("Win", () => Keys("win"));
        B("Enter", () => Keys("enter"));
        B("⌫", () => Keys("backspace"), 0.05f);
        B("−", () => Resize(-0.2f), 0.04f);
        B("+", () => Resize(0.2f), 0.04f);
        B("×", Hide, 0.04f);
        _status = Ui.Label(_root, "Connecting to the PC…", new Vector3(-w * 0.5f + 0.02f, h * 0.5f + 0.035f, -0.003f), 0.016f, Ui.Dim);
    }

    /// Development: square the screen up to the headset's actual view (see DeskBoard.PlaceForView).
    public void PlaceForView()
    {
        if (_root == null) return;
        _root.position = head.position + head.forward * 1.4f + head.up * 0.05f;
        _root.rotation = Quaternion.LookRotation(head.forward, head.up);
    }

    void Resize(float delta)
    {
        _width = Mathf.Clamp(_width + delta, 0.7f, 3.2f);
        Build();
    }

    public void Hide()
    {
        if (_root != null)
        {
            _planted = new Pose(_root.position, _root.rotation);
            Destroy(_root.gameObject);
        }
        _root = null;
        _kb = null;
        try { _cts?.Cancel(); } catch { }
        try { _ws?.Abort(); _ws?.Dispose(); } catch { }
        _ws = null;
    }

    void SetTexture(Texture2D tex)
    {
        var mpb = new MaterialPropertyBlock();
        mpb.SetTexture("_MainTex", tex);
        _screen.SetPropertyBlock(mpb);
    }

    // --- the connection -------------------------------------------------------------------------

    async void Connect()
    {
        _cts = new CancellationTokenSource();
        _ws = new ClientWebSocket();
        _ws.Options.SetRequestHeader("Authorization", "Bearer " + Token());
        var ws = _ws;
        try
        {
            await ws.ConnectAsync(new Uri(WsUrl()), _cts.Token);
            _ = Task.Run(() => Receive(ws, _cts.Token));
            Send(new { type = "view", max_width = 1920, fps = 15, quality = 72 });
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] desktop connect failed: " + e.Message);
            if (_status != null) _status.text = "Couldn't reach the PC: " + e.Message;
        }
    }

    async Task Receive(ClientWebSocket ws, CancellationToken ct)
    {
        var buffer = new byte[256 * 1024];
        try
        {
            while (ws.State == WebSocketState.Open && !ct.IsCancellationRequested)
            {
                using (var ms = new MemoryStream())
                {
                    WebSocketReceiveResult r;
                    do
                    {
                        r = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct);
                        if (r.MessageType == WebSocketMessageType.Close) return;
                        ms.Write(buffer, 0, r.Count);
                    } while (!r.EndOfMessage);
                    if (r.MessageType == WebSocketMessageType.Binary) Interlocked.Exchange(ref _frame, ms.ToArray());
                    else _messages.Enqueue(JObject.Parse(Encoding.UTF8.GetString(ms.ToArray())));
                }
            }
        }
        catch (Exception e) when (!(e is OperationCanceledException))
        {
            _messages.Enqueue(new JObject { ["type"] = "error", ["message"] = "Connection lost: " + e.Message });
        }
    }

    void Send(object msg)
    {
        var ws = _ws;
        if (ws == null || ws.State != WebSocketState.Open) return;
        var bytes = Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(msg));
        _ = SendRaw(ws, bytes);
    }

    async Task SendRaw(ClientWebSocket ws, byte[] bytes)
    {
        await _sendLock.WaitAsync();
        try { await ws.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, _cts.Token); }
        catch { }
        finally { _sendLock.Release(); }
    }

    // --- input -----------------------------------------------------------------------------------

    // Unity's quad UV runs bottom-up; the screen's y runs top-down.
    static object Pos(Vector2 uv) => new { x = uv.x, y = 1f - uv.y };

    void Down(Vector2 uv)
    {
        _pressed = true;
        Send(new { type = "mouse", action = "down", button = _rightClick ? "right" : "left", x = uv.x, y = 1f - uv.y });
    }

    void Up(Vector2 uv)
    {
        if (!_pressed) return;
        _pressed = false;
        if (uv.x < 0) uv = _lastSent;
        Send(new { type = "mouse", action = "up", button = _rightClick ? "right" : "left", x = uv.x, y = 1f - uv.y });
        if (_rightClick)
        {
            _rightClick = false;                         // one right-click, then back to normal
            _rightButton?.SetColor(Ui.BgLight);
        }
    }

    void Wheel(int delta)
    {
        var uv = _hover.x >= 0 ? _hover : (_lastSent.x >= 0 ? _lastSent : new Vector2(0.5f, 0.5f));
        Send(new { type = "mouse", action = "wheel", delta, x = uv.x, y = 1f - uv.y });
    }

    void Keys(params string[] keys) => Send(new { type = "keys", keys });

    void StepMonitor(int step)
    {
        if (_monitors == null || _monitors.Count == 0) return;
        var i = 0;
        for (var k = 0; k < _monitors.Count; k++)
            if ((int)_monitors[k]["index"] == _monitor) i = k;
        i = (i + step + _monitors.Count) % _monitors.Count;
        Send(new { type = "view", monitor = (int)_monitors[i]["index"] });
    }

    // The Quest's own keyboard (back by Jack's choice, 2026-10-26); a Bluetooth keyboard types in too.
    public void OpenKeyboard()
    {
        _kbText = "";
        _kb = TouchScreenKeyboard.Open("", TouchScreenKeyboardType.Default, false, true, false, false, "Type into the PC");
    }

    /// The Quest keyboard edits a text box; whatever changed in it is replayed into the PC.
    void PumpKeyboard()
    {
        if (_kb == null) return;
        var text = _kb.text ?? "";
        if (text != _kbText)
        {
            var common = 0;
            while (common < text.Length && common < _kbText.Length && text[common] == _kbText[common]) common++;
            for (var k = 0; k < _kbText.Length - common; k++) Keys("backspace");
            if (text.Length > common) Send(new { type = "text", text = text.Substring(common) });
            _kbText = text;
        }
        if (_kb.status != TouchScreenKeyboard.Status.Visible) _kb = null;
    }

    /// A Bluetooth keyboard paired to the headset.
    void PumpHardwareKeys()
    {
        var ctrl = Input.GetKey(KeyCode.LeftControl) || Input.GetKey(KeyCode.RightControl);
        var alt = Input.GetKey(KeyCode.LeftAlt) || Input.GetKey(KeyCode.RightAlt);
        if (ctrl || alt)
        {
            for (var c = KeyCode.A; c <= KeyCode.Z; c++)
                if (Input.GetKeyDown(c))
                {
                    if (ctrl && alt) Keys("ctrl", "alt", c.ToString().ToLowerInvariant());
                    else Keys(ctrl ? "ctrl" : "alt", c.ToString().ToLowerInvariant());
                }
            if (alt && Input.GetKeyDown(KeyCode.Tab)) Keys("alt", "tab");
            return;
        }
        var typed = new StringBuilder();
        foreach (var ch in Input.inputString)
        {
            if (ch == '\b')
            {
                Flush(typed);
                Keys("backspace");
            }
            else if (ch == '\n' || ch == '\r')
            {
                Flush(typed);
                Keys("enter");
            }
            else if (!char.IsControl(ch)) typed.Append(ch);
        }
        Flush(typed);
        (KeyCode code, string name)[] specials =
        {
            (KeyCode.Escape, "esc"), (KeyCode.Tab, "tab"), (KeyCode.Delete, "delete"), (KeyCode.Home, "home"),
            (KeyCode.End, "end"), (KeyCode.PageUp, "pageup"), (KeyCode.PageDown, "pagedown"), (KeyCode.LeftArrow, "left"),
            (KeyCode.RightArrow, "right"), (KeyCode.UpArrow, "up"), (KeyCode.DownArrow, "down"),
        };
        foreach (var (code, name) in specials)
            if (Input.GetKeyDown(code)) Keys(name);
        for (var f = 1; f <= 12; f++)
            if (Input.GetKeyDown(KeyCode.F1 + (f - 1))) Keys("f" + f);
    }

    void Flush(StringBuilder typed)
    {
        if (typed.Length == 0) return;
        Send(new { type = "text", text = typed.ToString() });
        typed.Clear();
    }

    void Update()
    {
        if (!Visible) return;
        while (_messages.TryDequeue(out var msg))
        {
            var kind = (string)msg["type"];
            if (kind == "monitors")
            {
                _monitors = msg["monitors"] as JArray;
                _monitor = (int?)msg["monitor"] ?? 0;
                foreach (var m in _monitors ?? new JArray())
                    if ((int)m["index"] == _monitor)
                    {
                        var aspect = (float)(int)m["height"] / Mathf.Max(1, (int)m["width"]);
                        if (Mathf.Abs(aspect - _aspect) > 0.01f)
                        {
                            _aspect = aspect;
                            Build();
                        }
                        _status.text = $"{m["name"]}  {(int)m["width"]}×{(int)m["height"]}";
                    }
                var pos = 1;
                for (var k = 0; k < (_monitors?.Count ?? 0); k++)
                    if ((int)_monitors[k]["index"] == _monitor) pos = k + 1;
                _monitorLabel?.SetLabel($"Screen {pos}/{_monitors?.Count ?? 0}");
            }
            else if (kind == "error" && _status != null) _status.text = (string)msg["message"];
        }
        var frame = Interlocked.Exchange(ref _frame, null);
        if (frame != null)
        {
            _tex ??= new Texture2D(2, 2, TextureFormat.RGB24, false);
            if (_tex.LoadImage(frame, false)) SetTexture(_tex);
        }
        // Mouse moves, at most 30 a second, only when the point actually moved.
        if (_hover.x >= 0 && Time.time - _lastMove > 1f / 30f && (_hover - _lastSent).sqrMagnitude > 1e-6f)
        {
            _lastMove = Time.time;
            _lastSent = _hover;
            Send(new { type = "mouse", action = "move", x = _hover.x, y = 1f - _hover.y });
        }
        // A controller's thumbstick scrolls whatever's under the pointer.
        var stick = OVRInput.Get(OVRInput.Axis2D.SecondaryThumbstick).y + OVRInput.Get(OVRInput.Axis2D.PrimaryThumbstick).y;
        // (Only while pointing at the screen: holding a panel, the thumbstick pushes/pulls it instead.)
        if (_hover.x >= 0 && Mathf.Abs(stick) > 0.5f && Time.frameCount % 6 == 0) Wheel(stick > 0 ? 120 : -120);
        PumpKeyboard();
        PumpHardwareKeys();
    }

    void OnDestroy() => Hide();
}
