// Over-the-air updates: the headset fetches its own new builds from Jarvis (routes/headset_app.py)
// over the same Tailscale path as everything else, so a build made at home reaches it at the office.
// On launch a newer build installs straight away (nothing is lost yet); while running it checks
// every few minutes and only says so -- "update yourself" installs it then. JarvisUpdater.java does
// the install; it closes Jarvis, and Jack reopens it from the library.
using System;
using System.Collections;
using System.IO;
using System.Security.Cryptography;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Networking;

public class AppUpdater : MonoBehaviour
{
    public Func<string> Http, Token;
    public Action<string> Status;

    const float CheckEverySeconds = 300f;

    bool _busy;
    long _announced;
    float _nextCheck = float.MaxValue;

    /// After pairing: install a newer build if there is one, then keep watching for the next.
    public void Begin()
    {
        _nextCheck = Time.unscaledTime + CheckEverySeconds;
        StartCoroutine(Check(install: true, quiet: true));
    }

    /// "Update yourself".
    public void UpdateNow() => StartCoroutine(Check(install: true, quiet: false));

    void Update()
    {
        if (Time.unscaledTime < _nextCheck) return;
        _nextCheck = Time.unscaledTime + CheckEverySeconds;
        StartCoroutine(Check(install: false, quiet: true));
    }

    IEnumerator Check(bool install, bool quiet)
    {
        if (_busy || string.IsNullOrEmpty(Token())) yield break;
        _busy = true;
        try
        {
            var req = UnityWebRequest.Get(Http() + "/api/headset/app/latest");
            req.SetRequestHeader("Authorization", "Bearer " + Token());
            req.timeout = 15;
            yield return req.SendWebRequest();
            if (req.result != UnityWebRequest.Result.Success)
            {
                Debug.Log($"[Jarvis] update check: {req.responseCode} {req.error}");
                if (!quiet) Status("I couldn't reach the build shelf: " + req.error);
                yield break;
            }
            var latest = JObject.Parse(req.downloadHandler.text);
            long code = (long)latest["version_code"], mine = InstalledVersion();
            Debug.Log($"[Jarvis] update check: installed {mine}, latest {code} ({latest["version_name"]})");
            if (code <= mine)
            {
                if (!quiet) Status("Already on the newest build.");
                yield break;
            }
            if (!install)
            {
                if (_announced != code) Status("A new Jarvis build is ready. Say \"update yourself\" when it suits you.");
                _announced = code;
                yield break;
            }
            yield return Install(latest);
        }
        finally
        {
            _busy = false;
        }
    }

    IEnumerator Install(JObject latest)
    {
        if (!CanInstall())
        {
            Status("I'm not allowed to install updates yet. Allow \"install unknown apps\" for Jarvis in Settings.");
            yield break;
        }
        Status($"Downloading the new build ({(long)latest["size"] / 1048576} MB)…");
        var path = Path.Combine(Application.temporaryCachePath, "update.apk");
        var req = new UnityWebRequest(Http() + "/api/headset/app/apk", "GET")
        {
            downloadHandler = new DownloadHandlerFile(path) { removeFileOnAbort = true },
            timeout = 600,
        };
        req.SetRequestHeader("Authorization", "Bearer " + Token());
        yield return req.SendWebRequest();
        if (req.result != UnityWebRequest.Result.Success)
        {
            Status("The download failed: " + req.error);
            yield break;
        }
        if (Sha256(path) != ((string)latest["sha256"]).ToLowerInvariant())
        {
            File.Delete(path);
            Status("The download came through damaged, so I didn't install it.");
            yield break;
        }
        Status("Installing. I'll close for a moment -- open me again from the library.");
        yield return new WaitForSecondsRealtime(2f);
#if UNITY_ANDROID && !UNITY_EDITOR
        using (var updater = new AndroidJavaClass("com.swayze.jarvis.JarvisUpdater"))
        {
            updater.CallStatic("install", Activity(), path);
            var deadline = Time.unscaledTime + 120f;
            var last = "";
            while (Time.unscaledTime < deadline)
            {
                var s = updater.CallStatic<string>("status");
                if (s != last) Debug.Log("[Jarvis] update status: " + s);
                last = s;
                if (s == "confirm") Status("Tap Update on the install prompt.");
                if (s.StartsWith("failed"))
                {
                    Status("The update didn't install: " + s.Substring(Math.Min(8, s.Length)));
                    yield break;
                }
                yield return new WaitForSecondsRealtime(0.5f);
            }
        }
#endif
    }

    static string Sha256(string path)
    {
        using (var sha = SHA256.Create())
        using (var f = File.OpenRead(path))
            return BitConverter.ToString(sha.ComputeHash(f)).Replace("-", "").ToLowerInvariant();
    }

    static long InstalledVersion()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        using (var updater = new AndroidJavaClass("com.swayze.jarvis.JarvisUpdater"))
            return updater.CallStatic<long>("installedVersion", Activity());
#else
        return long.MaxValue;
#endif
    }

    static bool CanInstall()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        using (var updater = new AndroidJavaClass("com.swayze.jarvis.JarvisUpdater"))
            return updater.CallStatic<bool>("canInstall", Activity());
#else
        return false;
#endif
    }

#if UNITY_ANDROID && !UNITY_EDITOR
    static AndroidJavaObject Activity()
    {
        using (var unity = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            return unity.GetStatic<AndroidJavaObject>("currentActivity");
    }
#endif
}
