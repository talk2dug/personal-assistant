// The headset app's brain-stem: pairs with Jarvis once, keeps the live connection up, runs the
// conversation, and drives the desk UI. All the thinking happens in Jarvis; this only
// listens, shows, plays and acts on what he says.
//
// Talking:   pinch the orb, press A/X, or "Talk" on the desk strip. "We're done" ends it.
// The board: B/Y shows or hides it; "Jarvis, show me the board" / "hide the board".
// Desk mode: "Jarvis, set my desk here" / "draw my desk" / "forget my desk".
using System;
using System.Collections;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Android;
using UnityEngine.Networking;

public class JarvisApp : MonoBehaviour
{
    [Header("Jarvis (over Tailscale)")]
    public string host = "100.111.112.87";
    public int port = 8080;
    public string deviceName = "Quest 3";

    [Header("Scene")]
    public JarvisOrb orb;
    public SpeechPlayer player;
    public HandInput input;
    public DeskManager desk;
    public DeskBoard board;
    public CardView card;
    public CameraLook look;
    public CanvasView canvas;
    public DesktopView desktop;
    public MediaView media;
    public VideoScreen video;

    const string TokenKey = "jarvis_device_token";
    const string WelcomeKey = "jarvis_welcome_v2";
    // A verbatim string: the line breaks below are the card's line breaks (cards wrap at 54).
    const string Welcome = @"TALK: pinch me, press A/X, or Talk on the strip.
Say ""we're done"" when you're finished.

DESK: ""Jarvis, set my desk here"" snaps to your table
(say ""scan my room"" once first, for that).
""Draw my desk"": pinch a corner, drag to the other.
""Forget my desk"" starts over.

LOOK: ask about what's in front of you, like
""what pins does this sensor need?"" One photo,
for that question only.

BOARD: B/Y or ""show / hide the board"". Tap a
sticky note, a light, or Canvas for my latest work.
""Come here"" brings me back in front of you.";
    const float BoardRefreshSeconds = 30f;

    JarvisLink _link;
    MicStreamer _mic;
    bool _open, _connecting, _ready, _autostart, _boardShownOnce, _testView, _snap;
    string _autoSay, _testCard, _testPlay;
    BrowserScreen _browser;
    DayWall _day;
    FarmView _farm;
    RoomScale _room;
    WallArt _wall;
    DocViewer _docs;
    ModelView _models;
    MjpegView _camView;
    HeadGimbal _gimbal;
    RoverBuilder _rover;
    StudioBench _studio;
    AppUpdater _updater;
    HeadsetRecorder _recorder;
    MatManager _mats;
    LampPins _lamps;
    float _nextBoardFetch;

    string Http => $"http://{host}:{port}";
    string Token => PlayerPrefs.GetString(TokenKey);

    void Awake()
    {
        _link = new JarvisLink();
        _mic = new MicStreamer();
        _mic.OnFrame = frame =>
        {
            if (_open) _link.SendAudio(frame);
            _recorder?.PushMic(frame);
        };
        _link.OnMessage += HandleMessage;
        _link.OnSay += HandleSay;
        _link.OnClosed += HandleClosed;
        player.OnPlayed += seq => _link.Send(new { type = "played", seq });

        // The orb is a button too: point at it and pinch.
        var orbButton = orb.gameObject.AddComponent<UiButton>();
        orb.gameObject.layer = Ui.Layer;
        orbButton.Init(null, null, Color.clear, Toggle);
        orbButton.OnHover = h => orb.Hovered = h;
        // ...and something to pick up: pinch right at it to move it out of the way (a fingertip poke
        // still talks). On the board, where he puts it is its spot from then on.
        var orbGrab = orb.gameObject.AddComponent<Grabbable>();
        orbGrab.target = orb.transform;
        orbGrab.scalable = false;
        orbGrab.OnGrabbed += _ => orb.Held = true;
        orbGrab.OnPlanted += _ =>
        {
            orb.Held = false;
            if (board.Visible) board.SetOrbSpot(orb.transform.position);
        };
        orb.ParkAt = () => (desk.Desk != null || _testView) && board.Visible ? board.OrbPark : (Vector3?)null;

        board.ToggleTalk = Toggle;
        board.Look = () => Ask("What am I looking at?", "dock-look");
        board.DeskHere = () => desk.SetHere();
        board.DrawDesk = () => desk.BeginDraw();
        board.HideBoard = () => board.Hide();
        board.TalkAbout = text => Ask(text, "board");
        board.ToggleCanvas = () => canvas.Toggle();
        board.ToggleDesktop = () => desktop.Toggle();
        desktop.WsUrl = () => $"ws://{host}:{port}/api/headset/desktop";
        desktop.Token = () => Token;
        board.ToggleMedia = () => media.Toggle();
        media.Http = () => Http;
        media.Token = () => Token;
        canvas.Http = () => Http;
        canvas.Token = () => Token;
        canvas.TalkAbout = text => Ask(text, "canvas");
        board.ToggleEntity = id => StartCoroutine(HomeToggle(id));
        board.ShowCard = (title, body) => card.Show(title, body, "Talk about it",
                                                    () => Ask($"Let's deal with this from the Needs board: {title}", "needs-sticky"));
        desk.OnDeskChanged += (t, size) =>
        {
            board.Attach(t, size);
            board.Show();
            _nextBoardFetch = 0f;
        };
        desk.OnStatus += s => orb.Status(s);
        _browser = gameObject.AddComponent<BrowserScreen>();
        _browser.head = orb.head;
        media.Browser = _browser;
        // Flip the left hand over, or tap thumb to middle finger: the main controls (WristMenu.cs).
        var wrist = gameObject.AddComponent<WristMenu>();
        wrist.hand = input.leftHand;
        wrist.skeleton = input.leftSkeleton;
        wrist.otherHand = input.rightHand;
        wrist.head = orb.head;
        wrist.Items.Add(("Talk", Toggle));
        wrist.Items.Add(("Look", () => Ask("What am I looking at?", "wrist-look")));
        wrist.Items.Add(("Media", () => media.Toggle()));
        wrist.Items.Add(("Desktop", () => desktop.Toggle()));
        wrist.Items.Add(("Canvas", () => canvas.Toggle()));
        wrist.Items.Add(("Board", () =>
        {
            if (board.Visible) board.Hide();
            else board.Show();
        }));
        wrist.Items.Add(("Browser", () => _browser.Open(BrowserScreen.Sites[0].url)));
        wrist.Items.Add(("Desk here", () => desk.SetHere()));
        _lamps = gameObject.AddComponent<LampPins>();
        _lamps.head = orb.head;
        _lamps.Toggle = id => StartCoroutine(HomeToggle(id));
        wrist.Items.Add(("Grid", OpenGrid));
        wrist.Items.Add(("Lights", () =>
        {
            _lamps.ShowPicker();
            _nextBoardFetch = 0f;
        }));
        _docs = gameObject.AddComponent<DocViewer>();
        _docs.head = orb.head;
        _docs.Http = () => Http;
        _docs.Token = () => Token;
        _models = gameObject.AddComponent<ModelView>();
        _models.head = orb.head;
        _models.Http = () => Http;
        _models.Token = () => Token;
        wrist.Items.Add(("3D", () =>
        {
            if (_models.Visible) _models.Close();
            else _models.Show();
        }));
        _camView = gameObject.AddComponent<MjpegView>();
        _camView.head = orb.head;
        _camView.Http = () => Http;
        _camView.Token = () => Token;
        _gimbal = gameObject.AddComponent<HeadGimbal>();
        _gimbal.head = orb.head;
        _gimbal.Http = () => Http;
        _gimbal.Token = () => Token;
        _gimbal.ShowCamera = key => _camView.Open(key, "Gimbal camera");
        wrist.Items.Add(("Gimbal", () =>
        {
            if (_gimbal.Tracking) _gimbal.StopTracking();
            else _gimbal.StartTracking();
        }));
        _mats = gameObject.AddComponent<MatManager>();
        _mats.head = orb.head;
        _mats.leftHand = input.leftHand;
        _mats.rightHand = input.rightHand;
        _mats.leftSkeleton = input.leftSkeleton;
        _mats.rightSkeleton = input.rightSkeleton;
        _mats.OnStatus += s => orb.Status(s);
        _rover = gameObject.AddComponent<RoverBuilder>();
        _rover.head = orb.head;
        _rover.Http = () => Http;
        _rover.Token = () => Token;
        _rover.NearestMat = p => _mats.Nearest(p);
        wrist.Items.Add(("Build", () =>
        {
            if (_rover.Visible) _rover.Close();
            else _rover.Open();
        }));
        // The design studio bench (StudioBench.cs): wrist Studio, or "open the studio".
        _studio = gameObject.AddComponent<StudioBench>();
        _studio.head = orb.head;
        _studio.input = input;
        _studio.Http = () => Http;
        _studio.Token = () => Token;
        _studio.NearestMat = p => _mats.Nearest(p);
        _studio.Desk = () => desk.Desk;
        wrist.Items.Add(("Studio", () =>
        {
            if (_studio.Visible) _studio.Close();
            else _studio.Open();
        }));
        // Over-the-air updates from Jarvis (AppUpdater.cs): on launch, and "update yourself".
        _updater = gameObject.AddComponent<AppUpdater>();
        _updater.Http = () => Http;
        _updater.Token = () => Token;
        _updater.Status = s => orb.Status(s);
        // Recording what he sees (HeadsetRecorder.cs): "start/stop recording", or wrist Record.
        _recorder = gameObject.AddComponent<HeadsetRecorder>();
        _recorder.head = orb.head;
        _recorder.Http = () => Http;
        _recorder.Token = () => Token;
        _recorder.Status = s => orb.Status(s);
        _recorder.PrivateOpen = () => media.PrivateUnlocked;
        _recorder.NeedMic = on =>
        {
            if (on && Permission.HasUserAuthorizedPermission(Permission.Microphone)) _mic.Start();
            else if (!on && !_open) _mic.Stop();
        };
        wrist.Items.Add(("Record", _recorder.Toggle));
        _day = gameObject.AddComponent<DayWall>();
        _day.head = orb.head;
        _day.Http = () => Http;
        _day.Token = () => Token;
        wrist.Items.Insert(5, ("Day", () =>
        {
            if (_day.Visible) _day.Hide();
            else _day.Show();
        }));
        // The print farm as little printers in the room (FarmView.cs): "show the printers", or wrist Printers.
        // The apartment as one space: no boundary, and features pinned where they live (RoomScale.cs).
        var room = gameObject.AddComponent<RoomScale>();
        room.head = orb.head;
        _room = room;
        // Where he is goes to Jarvis, so "how's the print going?" by the printers is about those printers.
        room.OnWhere += (where, near) => _link.Send(new { type = "where", room = where, near });
        _farm = gameObject.AddComponent<FarmView>();
        _farm.head = orb.head;
        _farm.room = room;
        _farm.Http = () => Http;
        _farm.Token = () => Token;
        _farm.OpenCamera = (key, title) => _camView.Open(key, title);
        wrist.Items.Add(("Printers", _farm.Toggle));
        // Metal prints designed for a real wall (WallArt.cs): "design for this wall".
        _wall = gameObject.AddComponent<WallArt>();
        _wall.head = orb.head;
        _wall.input = input;
        _wall.room = room;
        _wall.Http = () => Http;
        _wall.Token = () => Token;
        _wall.OnStatus += s => orb.Status(s);
        wrist.Items.Add(("Wall art", () =>
        {
            if (_wall.Visible) _wall.Hide();
            else _wall.Show();
        }));
        var appFocus = gameObject.AddComponent<AppFocus>();
        appFocus.head = orb.head;
        appFocus.JarvisTalking = () => player.Busy;
        ReadLaunchExtras();
    }

    IEnumerator Start()
    {
        if (_snap) StartCoroutine(Snap());
        Debug.Log($"[Jarvis] starting; paired={!string.IsNullOrEmpty(Token)}");
        if (!Permission.HasUserAuthorizedPermission(Permission.Microphone))
            Permission.RequestUserPermission(Permission.Microphone);
        yield return EnsurePaired();
        _updater.Begin();
        _recorder.Begin();
        StartCoroutine(StayConnected());
    }

    // --- pairing: the headset shows a code, Jack approves it in Jarvis -----------------------

    IEnumerator EnsurePaired()
    {
        while (string.IsNullOrEmpty(Token))
        {
            orb.SetState("pairing");
            orb.Status("Reaching Jarvis…");
            Debug.Log($"[Jarvis] requesting pairing from {Http}");
            var req = Post("/api/pair/request", JsonConvert.SerializeObject(new { name = deviceName }), auth: false);
            yield return req.SendWebRequest();
            if (req.result != UnityWebRequest.Result.Success)
            {
                Debug.LogWarning($"[Jarvis] pairing request failed: {req.result} {req.responseCode} {req.error}");
                orb.SetState("offline");
                orb.Status($"Can't reach Jarvis ({req.error}).\nIs Tailscale connected?");
                yield return new WaitForSeconds(5f);
                continue;
            }
            var r = JObject.Parse(req.downloadHandler.text);
            var code = (string)r["code"];
            Debug.Log($"[Jarvis] pairing code {code} shown; waiting for approval");
            orb.Status($"Pair this headset with Jarvis\n<size=90>{code.Substring(0, 3)} {code.Substring(3)}</size>\n" +
                       "Approve it on the Jarvis board,\nor tell Jarvis \"approve headset " + code + "\"");
            var deadline = Time.realtimeSinceStartup + (int)r["expires_in"];
            var body = JsonConvert.SerializeObject(new { request_id = (int)r["request_id"], poll_secret = (string)r["poll_secret"] });
            while (Time.realtimeSinceStartup < deadline)
            {
                yield return new WaitForSeconds(2f);
                var poll = Post("/api/pair/poll", body, auth: false);
                yield return poll.SendWebRequest();
                if (poll.result != UnityWebRequest.Result.Success) continue;
                var p = JObject.Parse(poll.downloadHandler.text);
                var status = (string)p["status"];
                if (status == "approved")
                {
                    Debug.Log("[Jarvis] paired");
                    PlayerPrefs.SetString(TokenKey, (string)p["token"]);
                    PlayerPrefs.Save();
                    orb.Status("Paired. Pinch me to talk.");
                    break;
                }
                if (status != "pending") break;     // expired / unknown: ask for a fresh code
            }
        }
    }

    UnityWebRequest Post(string path, string json, bool auth = true)
    {
        var req = new UnityWebRequest(Http + path, "POST")
        {
            uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(json)),
            downloadHandler = new DownloadHandlerBuffer(),
            timeout = 15,
        };
        req.SetRequestHeader("Content-Type", "application/json");
        if (auth) req.SetRequestHeader("Authorization", "Bearer " + Token);
        return req;
    }

    // --- the live connection ------------------------------------------------------------------

    IEnumerator StayConnected()
    {
        while (true)
        {
            if (!_link.Connected && !_connecting)
            {
                _connecting = true;
                _ready = false;
                var task = _link.Connect($"ws://{host}:{port}/api/live", Token);
                while (!task.IsCompleted) yield return null;
                _connecting = false;
                Debug.Log($"[Jarvis] live connect: {(task.IsFaulted ? task.Exception?.InnerException?.Message : "ok")}");
                if (task.IsFaulted)
                {
                    if (task.Exception?.InnerException is UnauthorizedAccessException)
                    {
                        PlayerPrefs.DeleteKey(TokenKey);    // revoked in Jarvis: pair again
                        yield return EnsurePaired();
                        continue;
                    }
                    orb.SetState("offline");
                    orb.Status(task.Exception?.InnerException is TimeoutException
                        ? "Can't reach Jarvis.\nIs Tailscale connected?"
                        : "Reconnecting to Jarvis…");
                    yield return new WaitForSeconds(3f);
                    continue;
                }
            }
            yield return new WaitForSeconds(1f);
        }
    }

    void HandleClosed(bool refused)
    {
        Debug.Log($"[Jarvis] connection closed (refused={refused})");
        _ready = false;
        if (_open) StopListening();
        orb.SetState("offline");
        if (refused) PlayerPrefs.DeleteKey(TokenKey);
    }

    void HandleMessage(JObject msg)
    {
        switch ((string)msg["type"])
        {
            case "ready":
                Debug.Log("[Jarvis] ready: " + msg.ToString(Formatting.None));
                _ready = true;
                orb.SetState("idle");
                orb.Status("Pinch me to talk.");
                if (!_boardShownOnce)
                {
                    // First thing he sees: the board -- on the desk if one is saved, else floating.
                    _boardShownOnce = true;
                    if (desk.Desk == null) board.Attach(null, Vector2.zero);
                    board.Show();
                    _nextBoardFetch = 0f;
                }
                if (PlayerPrefs.GetInt(WelcomeKey, 0) == 0)
                {
                    if (!_testView)                 // a test run mustn't use up his welcome
                    {
                        PlayerPrefs.SetInt(WelcomeKey, 1);
                        PlayerPrefs.Save();
                    }
                    card.Show("Good morning, sir", Welcome);
                }
                if (!string.IsNullOrEmpty(_testPlay)) media.PlayTest(_testPlay);
                if (_autostart) StartConversation();
                if (!string.IsNullOrEmpty(_testCard))
                {
                    var parts = _testCard.Split(new[] { "||" }, 2, StringSplitOptions.None);
                    card.Show(parts[0], parts.Length > 1 ? parts[1].Replace("|n", "\n") : "");
                }
                if (!string.IsNullOrEmpty(_autoSay))
                {
                    Ask(_autoSay);
                    _autoSay = null;
                }
                break;
            case "state":
                orb.SetState((string)msg["state"]);
                break;
            case "hearing":
                orb.Flash();
                break;
            case "heard":
                orb.ShowHeard((string)msg["text"]);
                break;
            case "stop_audio":
                player.StopAll();
                break;
            case "ended":
                StopListening();
                orb.SetState("idle");
                break;
            case "command":
                RunCommand((string)msg["name"]);
                break;
            case "look":
                var id = (int)msg["id"];
                orb.Status("Looking…");
                orb.Flash();
                StartCoroutine(look.Capture(jpeg =>
                    _link.Send(new { type = "frame", id, jpeg = jpeg == null ? "" : Convert.ToBase64String(jpeg) })));
                break;
            case "card":
                var kind = (string)msg["kind"];
                if (kind == "text") card.Show((string)msg["title"], (string)msg["body"]);
                else if (kind == "review_item") card.Show($"Review item #{msg["review_item_id"]}", "It's on the Jarvis board's review queue.");
                else if (kind == "document") _docs.Open(msg);
                else if (kind == "model") _models.Show((string)msg["model"], msg["shelf"] as JArray);
                break;
        }
    }

    void RunCommand(string name)
    {
        Debug.Log("[Jarvis] command " + name);
        switch (name)
        {
            case "desk_here": desk.SetHere(); break;
            case "desk_draw": desk.BeginDraw(); break;
            case "desk_draw_cancel":
                desk.CancelDraw();
                _wall.CancelDraw();
                break;
            case "desk_clear": desk.Clear(); break;
            case "board_show":
                if (desk.Desk == null) board.Attach(null, Vector2.zero);
                board.Show();
                _nextBoardFetch = 0f;
                break;
            case "board_hide": board.Hide(); break;
            case "board_reset": board.ResetLayout(); break;
            case "come_here":
                orb.Recall();
                board.Recall();
                break;
            case "canvas_show": canvas.Show(); break;
            case "desktop_show": desktop.Show(); break;
            case "desktop_hide": desktop.Hide(); break;
            case "media_show": media.Show(); break;
            case "media_live": media.Show("live"); break;
            case "media_hide":
                media.Hide();
                video.Close();
                _browser.Close();
                break;
            case "focus_jarvis": break;
            case "day_show": _day.Show(); break;
            case "doc_next": _docs.Next(); break;
            case "doc_prev": _docs.Previous(); break;
            case "doc_close": _docs.Close(); break;
            case "models_show": _models.Show(); break;
            case "models_hide": _models.Close(); break;
            case "gimbal_on": _gimbal.StartTracking(); break;
            case "gimbal_off": _gimbal.StopTracking(); break;
            case "gimbal_center": _gimbal.Recenter(); break;
            case "mat_setup": _mats.BeginSetup(); break;
            case "mat_cancel": _mats.CancelSetup(); break;
            case "mat_show": _mats.ShowAll(); break;
            case "mat_forget": _mats.ForgetAll(); break;
            case "pointers_off": input.RaysEnabled = false; break;
            case "pointers_on": input.RaysEnabled = true; break;
            case "rover_open": _rover.Open(); break;
            case "rover_close": _rover.Close(); break;
            case "farm_show": _farm.Show(); break;
            case "wall_draw": _wall.BeginDraw(); break;
            case "wall_show": _wall.Show(); break;
            case "wall_hide": _wall.Hide(); break;
            case "farm_hide": _farm.Hide(); break;
            case "studio_open": _studio.Open(); break;
            case "studio_close": _studio.Close(); break;
            case "app_update": _updater.UpdateNow(); break;
            case "record_start": _recorder.StartRecording(); break;
            case "record_stop": _recorder.StopRecording(); break;
            case "keyboard_show":
                if (_browser.Visible) _browser.OpenKeyboard();
                else if (desktop.Visible) desktop.OpenKeyboard();
                else orb.Status("Open the browser or your PC screen first.");
                break;
            case "rover_save": if (_rover.Visible) StartCoroutine(_rover.Save()); break;
            case "rover_bom": if (_rover.Visible) StartCoroutine(_rover.ShowBom()); break;
            case "grid_show": OpenGrid(); break;
            case "lamps_pick":
                _lamps.ShowPicker();
                _nextBoardFetch = 0f;
                break;
            case "day_hide": _day.Hide(); break;          // nothing to do: the headset keeps the hands with the app window
            case "media_pause":
                if (video.Visible) video.SetPaused(true);
                else if (_browser.Visible) _browser.Media(false);
                else AppFocus.MediaKey(false);
                break;
            case "media_resume":
                if (video.Visible) video.SetPaused(false);
                else if (_browser.Visible) _browser.Media(true);
                else AppFocus.MediaKey(true);
                break;
            default:
                if (name.StartsWith("room_here:"))
                {
                    _room.SetRoomHere(name.Substring(10));
                    break;
                }
                if (name.StartsWith("mat_setup:"))
                {
                    _mats.BeginSetup(name.Substring(10));
                    break;
                }
                if (name.StartsWith("rover_find:"))
                {
                    _rover.Find(name.Substring(11));
                    break;
                }
                if (name.StartsWith("rover_add:"))
                {
                    if (!_rover.Visible) _rover.Open();
                    _rover.Add(name.Substring(10));
                    break;
                }
                if (name.StartsWith("rover_load:"))
                {
                    StartCoroutine(_rover.Load(name.Substring(11)));
                    break;
                }
                if (name.StartsWith("rover_attach:"))
                {
                    // rover_attach:<part>:<hole>:<to id>:<to hole> (development: a snap without hands)
                    var a = name.Substring(13).Split(':');
                    if (a.Length == 4 && int.TryParse(a[1], out var h1) && int.TryParse(a[3], out var h2))
                        StartCoroutine(_rover.Attach(a[0], h1, a[2], h2));
                    break;
                }
                if (name.StartsWith("models_find:"))
                {
                    StartCoroutine(_models.ShowSearch(name.Substring(12)));
                    break;
                }
                if (name.StartsWith("doc_url:"))
                {
                    StartCoroutine(_docs.OpenUrl(name.Substring(8)));
                    break;
                }
                if (name.StartsWith("doc_page:") && int.TryParse(name.Substring(9), out var pageNo))
                {
                    _docs.Page(pageNo);
                    break;
                }
                if (name.StartsWith("web:"))
                {
                    _browser.Open(name.Substring(4));
                    break;
                }
                if (name.StartsWith("open_app:") && !MediaView.LaunchByName(name.Substring(9)))
                    orb.Status("That app isn't installed on the headset.");
                break;
            case "scan_room": _ = desk.LoadRoom(askToScan: true); break;
            case "canvas_hide": canvas.Hide(); break;
        }
    }

    void HandleSay(int seq, string text, byte[] wav)
    {
        orb.AppendReply(text);
        if (wav != null) player.Enqueue(seq, wav);
        else _link.Send(new { type = "played", seq });
    }

    // --- the conversation ---------------------------------------------------------------------

    void Toggle()
    {
        if (_open) EndConversation();
        else StartConversation();
    }

    /// Say something to Jarvis on his behalf (a board button), opening the conversation if needed.
    /// A typed turn. `via` names the button that sent it: the server lets a button press wait for an
    /// answer in progress instead of cutting it off, and drops a repeat press.
    void Ask(string text, string via = null)
    {
        if (!_open) StartConversation();
        if (_open) _link.Send(new { type = "text", text, via });
    }

    void StartConversation()
    {
        Debug.Log($"[Jarvis] start conversation (ready={_ready})");
        if (!_ready)
        {
            orb.Flash();
            return;
        }
        if (!Permission.HasUserAuthorizedPermission(Permission.Microphone))
        {
            Permission.RequestUserPermission(Permission.Microphone);
            orb.Status("I need the microphone to hear you.");
            return;
        }
        _open = true;
        _link.Send(new { type = "start" });
        _mic.Start();
        orb.SetState("listening");
        orb.Status("Listening…");
        board.SetTalking(true);
    }

    void EndConversation()
    {
        _link.Send(new { type = "end" });
        StopListening();
        orb.SetState("idle");
    }

    void StopListening()
    {
        _open = false;
        if (!_recorder.Recording) _mic.Stop();           // a recording keeps his voice
        board.SetTalking(false);
    }

    // --- the board's data -----------------------------------------------------------------------

    IEnumerator FetchBoard()
    {
        var req = UnityWebRequest.Get(Http + "/api/headset/board");
        req.SetRequestHeader("Authorization", "Bearer " + Token);
        req.timeout = 30;
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
        {
            Debug.LogWarning($"[Jarvis] board fetch failed: {req.responseCode} {req.error}");
            yield break;
        }
        try
        {
            var data = JObject.Parse(req.downloadHandler.text);
            if (board.Visible) board.Render(data);
            _lamps.SetHome(data["home"] as JArray);
        }
        catch (Exception e)
        {
            Debug.LogException(e);
        }
    }

    /// His ARES//GRID UI from the work Mac, relayed through Jarvis (routes/grid.py), in the browser screen.
    void OpenGrid() => _browser.Open(Http + "/api/headset/grid/ui?token=" + UnityEngine.Networking.UnityWebRequest.EscapeURL(Token));

    IEnumerator HomeToggle(string entityId)
    {
        var req = Post("/api/headset/home/control", JsonConvert.SerializeObject(new { entity_id = entityId, service = "toggle" }));
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
            Debug.LogWarning($"[Jarvis] home toggle {entityId} failed: {req.responseCode} {req.downloadHandler?.text}");
        _nextBoardFetch = Time.time + 1.5f;
    }

    void Update()
    {
        DevCommandFile();
        _link.Dispatch();
        orb.SpeechLevel = player.Level;
        orb.MicLevel = _mic.Level;
        if (_mic.Error != null && _open)
        {
            orb.Status("Microphone problem: " + _mic.Error);
            StopListening();
        }
        if (OVRInput.GetDown(OVRInput.Button.One) || OVRInput.GetDown(OVRInput.Button.Three)) Toggle();
        if (OVRInput.GetDown(OVRInput.Button.Two) || OVRInput.GetDown(OVRInput.Button.Four))
        {
            if (board.Visible) board.Hide();
            else RunCommand("board_show");
        }
        if (_testView && board.Visible && Time.frameCount % 30 == 0) board.PlaceForView();
        if (_testView && desktop.Visible && Time.frameCount % 30 == 0) desktop.PlaceForView();
        if (_testView && video.Visible && Time.frameCount % 30 == 0) video.PlaceForView();
        if (_testView && _browser.Visible && Time.frameCount % 30 == 0) _browser.PlaceForView();
        if (_testView && _day.Visible && Time.frameCount % 30 == 0) _day.PlaceForView();
        if (_testView && _farm.Visible && Time.frameCount % 30 == 0) _farm.PlaceForView();
        if (_testView && _docs.Visible && Time.frameCount % 30 == 0) _docs.PlaceForView();
        if (_testView && _models.Visible && Time.frameCount % 30 == 0) _models.PlaceForView();
        if (_testView && _rover.Visible && Time.frameCount % 30 == 0) _rover.PlaceForView();
        if (_testView && _studio.Visible && Time.frameCount % 30 == 0) _studio.PlaceForView();
        if (_testView && media.Visible && !video.Visible && Time.frameCount % 30 == 0) media.PlaceForView();
        if ((board.Visible || _lamps.NeedsHome) && !string.IsNullOrEmpty(Token) && Time.time >= _nextBoardFetch)
        {
            _nextBoardFetch = Time.time + BoardRefreshSeconds;
            StartCoroutine(FetchBoard());
        }
    }

    /// Development: render what the head sees (UI only, no passthrough) to files/snap.jpg and log
    /// where everything is, for checking the layout without wearing the headset.
    IEnumerator Snap()
    {
        yield return new WaitForSeconds(14f);
        var head = orb.head;
        Debug.Log($"[Jarvis] snap: head {head.position} fwd {head.forward} up {head.up}; orb {orb.transform.position}; " +
                  $"board visible={board.Visible} park={board.OrbPark} card={board.CardSpot}");
        var go = new GameObject("SnapCam");
        var cam = go.AddComponent<Camera>();
        cam.stereoTargetEye = StereoTargetEyeMask.None;
        cam.transform.SetPositionAndRotation(head.position, head.rotation);
        cam.fieldOfView = 90f;
        cam.nearClipPlane = 0.03f;
        cam.clearFlags = CameraClearFlags.SolidColor;
        cam.backgroundColor = new Color(0.2f, 0.2f, 0.22f, 1f);
        var rt = new RenderTexture(1024, 1024, 24);
        cam.targetTexture = rt;
        cam.Render();
        var prev = RenderTexture.active;
        RenderTexture.active = rt;
        var tex = new Texture2D(1024, 1024, TextureFormat.RGB24, false);
        tex.ReadPixels(new Rect(0, 0, 1024, 1024), 0, 0);
        tex.Apply();
        RenderTexture.active = prev;
        var path = System.IO.Path.Combine(Application.persistentDataPath, "snap.jpg");
        System.IO.File.WriteAllBytes(path, tex.EncodeToJPG(85));
        Debug.Log("[Jarvis] snap saved " + path);
        cam.targetTexture = null;
        Destroy(rt);
        Destroy(tex);
        Destroy(go);
    }

    // Who has the hands: an app window opened over Jarvis takes them (see MediaView.TakeFocus).
    void OnApplicationFocus(bool focused) => Debug.Log("[Jarvis] app focus: " + focused);

    /// Development builds: `adb shell "echo <command> > .../files/cmd"` runs a headset command, so
    /// focus and media can be tested from the PC while nobody's hands are free.
    float _nextCmdCheck;

    void DevCommandFile()
    {
        if (!Debug.isDebugBuild || Time.unscaledTime < _nextCmdCheck) return;
        _nextCmdCheck = Time.unscaledTime + 1f;
        var path = System.IO.Path.Combine(Application.persistentDataPath, "cmd");
        if (!System.IO.File.Exists(path)) return;
        var cmd = System.IO.File.ReadAllText(path).Trim();
        System.IO.File.Delete(path);
        Debug.Log("[Jarvis] dev command: " + cmd);
        if (cmd.Length > 0) RunCommand(cmd);
    }

    void OnApplicationPause(bool paused)
    {
        // Headset off (or the app put away): the conversation ends with it.
        if (paused && _open) EndConversation();
    }

    void OnDestroy()
    {
        _mic?.Stop();
        _link?.Dispose();
    }

    /// Development builds only: `am start ... --ez autostart true --es say "..."` lets the
    /// conversation be driven from the PC for testing without wearing the headset.
    void ReadLaunchExtras()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        if (!Debug.isDebugBuild) return;
        try
        {
            using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var activity = unity.GetStatic<AndroidJavaObject>("currentActivity"))
            using (var intent = activity.Call<AndroidJavaObject>("getIntent"))
            {
                _autostart = intent.Call<bool>("getBooleanExtra", "autostart", false);
                _autoSay = intent.Call<string>("getStringExtra", "say");
                _testView = intent.Call<bool>("getBooleanExtra", "testview", false);
                _testCard = intent.Call<string>("getStringExtra", "card");
                _snap = intent.Call<bool>("getBooleanExtra", "snap", false);
                _testPlay = intent.Call<string>("getStringExtra", "play");
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] couldn't read launch extras: " + e.Message);
        }
#endif
    }
}
