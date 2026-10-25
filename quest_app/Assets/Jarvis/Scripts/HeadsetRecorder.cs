// Recording what Jack sees: "start recording" / "stop recording", or wrist Record. The headset's own
// compositor output (the room through passthrough plus everything Jarvis draws), with his voice
// and Jarvis's, goes to an MP4 (JarvisRecorder.java) and is uploaded to Jarvis when he stops
// (routes/headset_recordings.py -> Jarvis Generated/recordings). A red REC and the time sit low in
// his view while it runs.
//
// Never while the private library is open: it won't start, and if the library is unlocked
// mid-recording the file is deleted on the headset, never uploaded.
using System;
using System.Collections;
using System.IO;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class HeadsetRecorder : MonoBehaviour
{
    public Transform head;
    public Func<string> Http, Token;
    public Action<string> Status;
    public Func<bool> PrivateOpen;
    /// Keep the mic running for the recording (true) or let it go (false).
    public Action<bool> NeedMic;

    public bool Recording { get; private set; }

    const float MaxSeconds = 30f * 60f;

    string _path, _lastStatus = "";
    bool _starting, _discard;
    float _startedAt, _nextPoll;
    TextMesh _rec;
#if UNITY_ANDROID && !UNITY_EDITOR
    AndroidJavaClass _java;
#endif

    string Folder => Path.Combine(Application.persistentDataPath, "recordings");

    /// After pairing: upload anything a crash or a dropped connection left behind.
    public void Begin() => StartCoroutine(UploadLeftovers());

    public void Toggle()
    {
        if (Recording || _starting) StopRecording();
        else StartRecording();
    }

    public void StartRecording()
    {
        if (Recording || _starting) return;
        if (PrivateOpen())
        {
            Status("I don't record while your private library is open.");
            return;
        }
#if UNITY_ANDROID && !UNITY_EDITOR
        Directory.CreateDirectory(Folder);
        _path = Path.Combine(Folder, DateTime.Now.ToString("yyyy-MM-dd_HH-mm-ss") + ".mp4");
        _discard = false;
        _starting = true;
        _lastStatus = "";
        Java().CallStatic("start", Activity(), _path);
        Status("Starting the recording…");
#else
        Status("Recording works on the headset only.");
#endif
    }

    public void StopRecording()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        if (Recording || _starting) Java().CallStatic("stop");
#endif
    }

    /// The conversation mic's frames (called on the mic thread).
    public void PushMic(byte[] frame)
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        if (Recording) Java().CallStatic("pushMic", frame);
#endif
    }

    void Update()
    {
        if (!Recording && !_starting) return;
        if (Recording)
        {
            var t = Time.unscaledTime - _startedAt;
            if (_rec != null)
                _rec.text = $"<color=#ff4a40>{(Mathf.Repeat(t, 1f) < 0.6f ? "●" : " ")} REC</color> {(int)t / 60}:{(int)t % 60:00}";
            if (t > MaxSeconds) StopRecording();
            if (PrivateOpen() && !_discard)
            {
                _discard = true;                              // never keep what the private library showed
                File.WriteAllText(_path + ".discard", "");    // ...even if Jarvis dies before the file is finished
                StopRecording();
            }
        }
        if (Time.unscaledTime < _nextPoll) return;
        _nextPoll = Time.unscaledTime + 0.25f;
#if UNITY_ANDROID && !UNITY_EDITOR
        var s = Java().CallStatic<string>("status") ?? "";
        if (s == _lastStatus) return;
        _lastStatus = s;
        Debug.Log("[Jarvis] recorder: " + s);
        if (s == "recording")
        {
            _starting = false;
            Recording = true;
            _startedAt = Time.unscaledTime;
            NeedMic(true);
            ShowRec(true);
            Status("Recording.");
        }
        else if (s.StartsWith("saved:"))
        {
            Finished();
            if (_discard)
            {
                File.Delete(_path);
                File.Delete(_path + ".discard");
                Status("I deleted that recording -- the private library was opened during it.");
            }
            else StartCoroutine(Upload(_path, true));
        }
        else if (s.StartsWith("failed"))
        {
            Finished();
            Status("The recording didn't work: " + s.Substring(Math.Min(8, s.Length)));
        }
#endif
    }

    void Finished()
    {
        _starting = false;
        if (Recording) NeedMic(false);
        Recording = false;
        ShowRec(false);
    }

    void OnApplicationPause(bool paused)
    {
        if (paused && Recording) StopRecording();             // headset off: finish the file
    }

    void ShowRec(bool on)
    {
        if (!on)
        {
            if (_rec != null) Destroy(_rec.gameObject);
            _rec = null;
            return;
        }
        if (_rec != null) return;
        var go = new GameObject("REC");
        go.transform.SetParent(head, false);
        go.transform.localPosition = new Vector3(-0.16f, -0.16f, 0.6f);
        _rec = Ui.Label(go.transform, "", Vector3.zero, 0.022f, Ui.Text, TextAnchor.MiddleLeft, "REC label");
    }

    IEnumerator Upload(string path, bool tell)
    {
        if (!File.Exists(path)) yield break;
        var mb = new FileInfo(path).Length / 1048576f;
        if (tell) Status($"Saving the recording to Jarvis ({mb:F0} MB)…");
        var req = new UnityWebRequest(Http() + "/api/headset/recordings", "POST")
        {
            uploadHandler = new UploadHandlerFile(path),
            downloadHandler = new DownloadHandlerBuffer(),
            timeout = 1800,
        };
        req.uploadHandler.contentType = "video/mp4";
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
        {
            Debug.Log($"[Jarvis] recording upload failed: {req.responseCode} {req.error}");
            if (tell) Status("I couldn't send the recording to Jarvis yet -- I'll try again next time I start.");
            yield break;
        }
        var name = (string)JObject.Parse(req.downloadHandler.text)["name"];
        req.Dispose();
        File.Delete(path);
        Debug.Log("[Jarvis] recording uploaded: " + name);
        if (tell) Status($"Saved: Jarvis Generated / recordings / {name}");
    }

    IEnumerator UploadLeftovers()
    {
        if (!Directory.Exists(Folder)) yield break;
        foreach (var f in Directory.GetFiles(Folder, "*.mp4"))
        {
            if (f == _path) continue;
            if (File.Exists(f + ".discard"))
            {
                File.Delete(f);
                File.Delete(f + ".discard");
                continue;
            }
            yield return Upload(f, false);
        }
    }

#if UNITY_ANDROID && !UNITY_EDITOR
    AndroidJavaClass Java() => _java ??= new AndroidJavaClass("com.swayze.jarvis.JarvisRecorder");

    static AndroidJavaObject Activity()
    {
        using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            return unity.GetStatic<AndroidJavaObject>("currentActivity");
    }
#endif
}
