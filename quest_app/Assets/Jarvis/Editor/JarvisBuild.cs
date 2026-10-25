// Builds the scene and the APK from the command line:
//   Unity.exe -batchmode -quit -projectPath quest_app -buildTarget Android
//             -executeMethod JarvisBuild.SceneAndApk [-dev] -logFile build.log
// The APK lands in C:\Android\builds\jarvis.apk, outside the repo.
using System.IO;
using System.Linq;
using System.Xml;
using UnityEditor;
using UnityEditor.Android;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class JarvisBuild
{
    const string ScenePath = "Assets/Jarvis/Jarvis.unity";
    const string ApkPath = "C:/Android/builds/jarvis.apk";

    /// Configure the project, build the scene, build the APK -- one Unity start-up instead of three.
    public static void All()
    {
        JarvisProjectSetup.Configure();
        SceneAndApk();
    }

    public static void SceneAndApk()
    {
        BuildScene();
        BuildApk();
    }

    public static void BuildScene()
    {
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);

        // The headset: Meta's camera rig with passthrough underneath everything (mixed reality).
        var rigPrefab = AssetDatabase.LoadAssetAtPath<GameObject>("Packages/com.meta.xr.sdk.core/Prefabs/OVRCameraRig.prefab");
        var rig = (GameObject)PrefabUtility.InstantiatePrefab(rigPrefab);
        rig.GetComponent<OVRManager>().isInsightPassthroughEnabled = true;
        rig.AddComponent<OVRPassthroughLayer>();
        var trackingSpace = rig.transform.Find("TrackingSpace");
        var head = trackingSpace.Find("CenterEyeAnchor");
        var cam = head.GetComponent<Camera>();
        cam.clearFlags = CameraClearFlags.SolidColor;
        cam.backgroundColor = new Color(0f, 0f, 0f, 0f);        // let the real room show through
        cam.nearClipPlane = 0.03f;

        var (left, leftSkel) = AddHand(trackingSpace.Find("LeftHandAnchor"), "LeftHand", 0, OVRSkeleton.SkeletonType.XRHandLeft);
        var (right, rightSkel) = AddHand(trackingSpace.Find("RightHandAnchor"), "RightHand", 1, OVRSkeleton.SkeletonType.XRHandRight);

        // The UI kit's materials, referenced here so their shaders ship in the build.
        var font = Resources.GetBuiltinResource<Font>("LegacyRuntime.ttf");
        var uiAssets = new GameObject("UiAssets").AddComponent<UiAssets>();
        uiAssets.panel = Mat("PanelMaterial", "Sprites/Default", Color.white);
        uiAssets.panelBack = Mat("PanelBackMaterial", "Jarvis/Panel", Color.white);
        uiAssets.hole = Mat("VideoHoleMaterial", "Jarvis/Hole", Color.clear);
        uiAssets.model = Mat("ModelMaterial", "Meta/Lit", Color.white);
        uiAssets.line = Mat("LineMaterial", "Sprites/Default", Color.white);
        uiAssets.text = TextMaterial(font);
        uiAssets.font = font;
        uiAssets.video = Mat("CanvasMaterial", "Unlit/Texture", Color.white);

        // The room scan (tables for desk mode).
        // Loaded by DeskManager without asking for a scan: MRUK's own startup load sends him into
        // Space Setup on EVERY launch until the room is scanned. "Scan my room" asks instead.
        var mruk = new GameObject("MRUK").AddComponent<Meta.XR.MRUtilityKit.MRUK>();
        mruk.SceneSettings ??= new Meta.XR.MRUtilityKit.MRUK.MRUKSettings();
        mruk.SceneSettings.LoadSceneOnStartup = false;

        // Jarvis's orb.
        var orbGo = GameObject.CreatePrimitive(PrimitiveType.Sphere);
        orbGo.name = "Jarvis";
        orbGo.transform.localScale = Vector3.one * 0.12f;
        orbGo.GetComponent<Renderer>().sharedMaterial = Mat("OrbMaterial", "Unlit/Color", new Color(0.22f, 0.32f, 0.55f));
        orbGo.AddComponent<AudioSource>();
        var player = orbGo.AddComponent<SpeechPlayer>();
        var orb = orbGo.AddComponent<JarvisOrb>();
        orb.head = head;
        orb.body = orbGo.GetComponent<Renderer>();

        var captionGo = new GameObject("Caption");
        var caption = captionGo.AddComponent<TextMesh>();
        caption.font = font;
        captionGo.GetComponent<MeshRenderer>().sharedMaterial = uiAssets.text;
        caption.fontSize = 48;
        caption.characterSize = 0.0035f;
        caption.anchor = TextAnchor.LowerCenter;
        caption.alignment = TextAlignment.Center;
        caption.richText = true;
        caption.color = Color.white;
        orb.caption = caption;

        // Pointing, the desk, the board, cards, the camera.
        var ui = new GameObject("Interaction");
        var input = ui.AddComponent<HandInput>();
        input.leftHand = left;
        input.rightHand = right;
        input.leftSkeleton = leftSkel;
        input.rightSkeleton = rightSkel;
        input.trackingSpace = trackingSpace;
        input.head = head;
        var desk = new GameObject("DeskManager").AddComponent<DeskManager>();
        desk.head = head;
        desk.input = input;
        var board = new GameObject("DeskBoard").AddComponent<DeskBoard>();
        board.head = head;
        var card = new GameObject("CardView").AddComponent<CardView>();
        card.head = head;
        card.board = board;
        var lookGo = new GameObject("CameraLook");
        var access = lookGo.AddComponent<Meta.XR.PassthroughCameraAccess>();
        access.CameraPosition = Meta.XR.PassthroughCameraAccess.CameraPositionType.Left;
        access.RequestedResolution = new Vector2Int(1280, 960);
        access.enabled = false;                                 // on only for the moment of a look
        var look = lookGo.AddComponent<CameraLook>();
        look.access = access;

        var canvasView = new GameObject("CanvasView").AddComponent<CanvasView>();
        canvasView.head = head;
        canvasView.board = board;
        canvasView.imageMaterial = Mat("CanvasMaterial", "Unlit/Texture", Color.white);

        var desktopView = new GameObject("DesktopView").AddComponent<DesktopView>();
        desktopView.head = head;
        desktopView.board = board;
        desktopView.imageMaterial = Mat("CanvasMaterial", "Unlit/Texture", Color.white);

        var videoScreen = new GameObject("VideoScreen").AddComponent<VideoScreen>();
        videoScreen.head = head;
        var mediaView = new GameObject("MediaView").AddComponent<MediaView>();
        mediaView.head = head;
        mediaView.screen = videoScreen;

        var app = new GameObject("JarvisApp").AddComponent<JarvisApp>();
        app.orb = orb;
        app.player = player;
        app.input = input;
        app.desk = desk;
        app.board = board;
        app.card = card;
        app.look = look;
        app.canvas = canvasView;
        app.desktop = desktopView;
        app.media = mediaView;
        app.video = videoScreen;

        EditorSceneManager.SaveScene(scene, ScenePath);
        EditorBuildSettings.scenes = new[] { new EditorBuildSettingsScene(ScenePath, true) };
        AssetDatabase.SaveAssets();
        Debug.Log("[JarvisBuild] scene built");
    }

    static (OVRHand, OVRSkeleton) AddHand(Transform anchor, string name, int handType, OVRSkeleton.SkeletonType skeletonType)
    {
        var go = new GameObject(name);
        go.transform.SetParent(anchor, false);
        var hand = go.AddComponent<OVRHand>();
        var so = new SerializedObject(hand);
        so.FindProperty("HandType").intValue = handType;      // OVRHand.Hand: HandLeft=0, HandRight=1
        so.ApplyModifiedPropertiesWithoutUndo();
        // Fingertip positions, for poking buttons and drawing the desk. Not rendered.
        var skeleton = go.AddComponent<OVRSkeleton>();
        var sk = new SerializedObject(skeleton);
        sk.FindProperty("_skeletonType").intValue = (int)skeletonType;
        sk.ApplyModifiedPropertiesWithoutUndo();
        return (hand, skeleton);
    }

    static Material Mat(string name, string shader, Color color)
    {
        var path = $"Assets/Jarvis/{name}.mat";
        var mat = AssetDatabase.LoadAssetAtPath<Material>(path);
        if (mat != null) return mat;
        mat = new Material(Shader.Find(shader)) { color = color };
        AssetDatabase.CreateAsset(mat, path);
        return mat;
    }

    /// Text drawn after every panel (queue 3100) so it never sinks behind one.
    static Material TextMaterial(Font font)
    {
        const string path = "Assets/Jarvis/TextMaterial.mat";
        var mat = AssetDatabase.LoadAssetAtPath<Material>(path);
        if (mat == null)
        {
            mat = new Material(Shader.Find("Jarvis/Text"));
            AssetDatabase.CreateAsset(mat, path);
        }
        mat.shader = Shader.Find("Jarvis/Text");
        mat.mainTexture = font.material.mainTexture;
        mat.renderQueue = 3100;
        EditorUtility.SetDirty(mat);
        return mat;
    }

    public static void BuildApk()
    {
        Directory.CreateDirectory(Path.GetDirectoryName(ApkPath));
        var dev = System.Environment.GetCommandLineArgs().Contains("-dev");
        // Every build gets a newer version code (minutes since 2026), which is how the headset's
        // AppUpdater knows a build is new. Stamped for this build only, so ProjectSettings stays put.
        var now = System.DateTime.UtcNow;
        var code = (int)(now - new System.DateTime(2026, 1, 1, 0, 0, 0, System.DateTimeKind.Utc)).TotalMinutes;
        var name = $"0.{now:yyMMdd}.{now:HHmm}";
        var (oldCode, oldName) = (PlayerSettings.Android.bundleVersionCode, PlayerSettings.bundleVersion);
        PlayerSettings.Android.bundleVersionCode = code;
        PlayerSettings.bundleVersion = name;
        File.Delete(ApkPath + ".json");                     // nothing is offered while a build is under way
        BuildReport report;
        try
        {
            report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
            {
                scenes = new[] { ScenePath },
                locationPathName = ApkPath,
                target = BuildTarget.Android,
                options = dev ? BuildOptions.Development : BuildOptions.None,
            });
        }
        finally
        {
            PlayerSettings.Android.bundleVersionCode = oldCode;
            PlayerSettings.bundleVersion = oldName;
        }
        Debug.Log($"[JarvisBuild] {report.summary.result}: {report.summary.totalSize} bytes, " +
                  $"{report.summary.totalErrors} errors, dev={dev}, version {name} ({code})");
        if (report.summary.result != BuildResult.Succeeded)
            EditorApplication.Exit(1);
        WriteSidecar(code, name, dev, now);
    }

    /// jarvis.apk.json, read by Jarvis's /api/headset/app/latest. Written last, after the APK is whole.
    static void WriteSidecar(int code, string name, bool dev, System.DateTime built)
    {
        string sha;
        using (var hash = System.Security.Cryptography.SHA256.Create())
        using (var f = File.OpenRead(ApkPath))
            sha = System.BitConverter.ToString(hash.ComputeHash(f)).Replace("-", "").ToLowerInvariant();
        var size = new FileInfo(ApkPath).Length;
        File.WriteAllText(ApkPath + ".json",
            $"{{\"version_code\": {code}, \"version_name\": \"{name}\", \"built\": \"{built:yyyy-MM-ddTHH:mm:ssZ}\", " +
            $"\"size\": {size}, \"sha256\": \"{sha}\", \"dev\": {(dev ? "true" : "false")}}}");
    }
}

/// Adds the permissions the app actually uses to the generated manifest. Unity only adds
/// RECORD_AUDIO itself when its own Microphone class is used; this app reads the mic through
/// AudioRecord (for echo cancellation), so it has to be declared here.
public class JarvisManifest : IPostGenerateGradleAndroidProject
{
    public int callbackOrder => 1000;

    static readonly string[] Permissions =
    {
        "android.permission.RECORD_AUDIO",
        "android.permission.MODIFY_AUDIO_SETTINGS",
        "android.permission.INTERNET",
        "android.permission.CAMERA",                       // Phase 2: Jarvis's "look"
        "horizonos.permission.HEADSET_CAMERA",
        "android.permission.REORDER_TASKS",                // "back to Jarvis" from an app window
        "android.permission.REQUEST_INSTALL_PACKAGES",     // over-the-air updates (AppUpdater.cs)
        "android.permission.UPDATE_PACKAGES_WITHOUT_USER_ACTION",
        "android.permission.FOREGROUND_SERVICE",             // recording what he sees (JarvisRecorder.java)
        "android.permission.FOREGROUND_SERVICE_MEDIA_PROJECTION",
        "android.permission.POST_NOTIFICATIONS",
    };

    public void OnPostGenerateGradleAndroidProject(string path)
    {
        var manifestPath = Path.Combine(path, "src", "main", "AndroidManifest.xml");
        var doc = new XmlDocument();
        doc.Load(manifestPath);
        const string ns = "http://schemas.android.com/apk/res/android";
        var root = doc.DocumentElement;
        foreach (var perm in Permissions)
        {
            var exists = root.SelectNodes("uses-permission").Cast<XmlElement>()
                .Any(e => e.GetAttribute("name", ns) == perm);
            if (exists) continue;
            var el = doc.CreateElement("uses-permission");
            el.SetAttribute("name", ns, perm);
            root.PrependChild(el);
        }
        AddQueries(doc, ns);
        doc.Save(manifestPath);
    }

    static readonly string[] Launchable =
    {
        "com.google.android.apps.youtube.vr.oculus", "com.amazon.avod.thirdpartyclient", "tv.pluto.oculus.pwa",
        "com.espn.score_center", "com.bigscreenvr.bigscreen", "com.oculus.browser",
    };

    static void AddQueries(XmlDocument doc, string ns)
    {
        var root = doc.DocumentElement;
        var queries = root.SelectSingleNode("queries") as XmlElement;
        if (queries == null)
        {
            queries = doc.CreateElement("queries");
            root.AppendChild(queries);
        }
        foreach (var pkg in Launchable)
        {
            var el = doc.CreateElement("package");
            el.SetAttribute("name", ns, pkg);
            queries.AppendChild(el);
        }
        var intent = doc.CreateElement("intent");
        var action = doc.CreateElement("action");
        action.SetAttribute("name", ns, "android.intent.action.VIEW");
        var data = doc.CreateElement("data");
        data.SetAttribute("scheme", ns, "https");
        intent.AppendChild(action);
        intent.AppendChild(data);
        queries.AppendChild(intent);
    }
}
