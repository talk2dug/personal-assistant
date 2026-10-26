// Configures the Quest project from the command line, so nothing about the build depends on
// someone clicking through Unity's settings windows. Run with:
//   Unity.exe -batchmode -quit -projectPath quest_app -buildTarget Android
//             -executeMethod JarvisProjectSetup.Configure -logFile setup.log
// then JarvisBuild.BuildApk to produce the APK.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.XR.Management;
using UnityEditor.XR.Management.Metadata;
using UnityEditor.XR.OpenXR.Features;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.XR.Management;
using UnityEngine.XR.OpenXR;

public static class JarvisProjectSetup
{
    const string AppId = "com.swayze.jarvis";

    public static void Configure()
    {
        if (EditorUserBuildSettings.activeBuildTarget != BuildTarget.Android)
            EditorUserBuildSettings.SwitchActiveBuildTarget(BuildTargetGroup.Android, BuildTarget.Android);

        ConfigurePlayer();
        ConfigureXRManagement();
        ConfigureOpenXRFeatures();
        ConfigureMetaProject();
        AssetDatabase.SaveAssets();
        RunMetaFixes();
        AssetDatabase.SaveAssets();
        Debug.Log("[JarvisSetup] configured");
    }

    static void ConfigurePlayer()
    {
        PlayerSettings.companyName = "Swayze";
        PlayerSettings.productName = "Jarvis";
        PlayerSettings.SetApplicationIdentifier(NamedBuildTarget.Android, AppId);
        PlayerSettings.bundleVersion = "0.1.0";
        PlayerSettings.Android.bundleVersionCode = 1;
        PlayerSettings.SetScriptingBackend(NamedBuildTarget.Android, ScriptingImplementation.IL2CPP);
        PlayerSettings.Android.targetArchitectures = AndroidArchitecture.ARM64;
        PlayerSettings.Android.minSdkVersion = AndroidSdkVersions.AndroidApiLevel32;
        PlayerSettings.colorSpace = ColorSpace.Linear;
        PlayerSettings.SetUseDefaultGraphicsAPIs(BuildTarget.Android, false);
        PlayerSettings.SetGraphicsAPIs(BuildTarget.Android, new[] { GraphicsDeviceType.Vulkan });
        // The app talks to Jarvis over the network and streams the microphone.
        PlayerSettings.Android.forceInternetPermission = true;
        PlayerSettings.insecureHttpOption = InsecureHttpOption.AlwaysAllowed;   // ws:// over the tailnet
        PlayerSettings.SetManagedStrippingLevel(NamedBuildTarget.Android, ManagedStrippingLevel.Minimal);
        EditorUserBuildSettings.androidBuildSubtarget = MobileTextureSubtarget.ASTC;
    }

    static void ConfigureXRManagement()
    {
        if (!EditorBuildSettings.TryGetConfigObject(XRGeneralSettings.k_SettingsKey, out XRGeneralSettingsPerBuildTarget perTarget))
        {
            Directory.CreateDirectory("Assets/XR");
            perTarget = ScriptableObject.CreateInstance<XRGeneralSettingsPerBuildTarget>();
            AssetDatabase.CreateAsset(perTarget, "Assets/XR/XRGeneralSettingsPerBuildTarget.asset");
            EditorBuildSettings.AddConfigObject(XRGeneralSettings.k_SettingsKey, perTarget, true);
        }
        if (!perTarget.HasSettingsForBuildTarget(BuildTargetGroup.Android))
            perTarget.CreateDefaultSettingsForBuildTarget(BuildTargetGroup.Android);
        if (!perTarget.HasManagerSettingsForBuildTarget(BuildTargetGroup.Android))
            perTarget.CreateDefaultManagerSettingsForBuildTarget(BuildTargetGroup.Android);
        var general = perTarget.SettingsForBuildTarget(BuildTargetGroup.Android);
        general.InitManagerOnStart = true;
        var ok = XRPackageMetadataStore.AssignLoader(general.Manager, typeof(OpenXRLoader).FullName, BuildTargetGroup.Android);
        Debug.Log($"[JarvisSetup] OpenXR loader assigned for Android: {ok}");
        EditorUtility.SetDirty(general);
        EditorUtility.SetDirty(perTarget);
    }

    static readonly string[] WantedFeatures =
    {
        "Meta.XR.MetaXRFeature",
        "UnityEngine.XR.OpenXR.Features.MetaQuestSupport.MetaQuestFeature",
        "UnityEngine.XR.Hands.OpenXR.HandTracking",
        "UnityEngine.XR.OpenXR.Features.Interactions.OculusTouchControllerProfile",
        "UnityEngine.XR.OpenXR.Features.Interactions.MetaQuestTouchPlusControllerProfile",
        "UnityEngine.XR.OpenXR.Features.Interactions.HandInteractionProfile",
    };

    // Unity's aim-pose feature needs the new Input System as the active input handler and throws
    // every frame without it. The app takes its pointing pose from OVRHand instead.
    static readonly string[] UnwantedFeatures = { "UnityEngine.XR.Hands.OpenXR.MetaHandTrackingAim" };

    static void ConfigureOpenXRFeatures()
    {
        FeatureHelpers.RefreshFeatures(BuildTargetGroup.Android);
        var settings = OpenXRSettings.GetSettingsForBuildTargetGroup(BuildTargetGroup.Android);
        foreach (var feature in settings.GetFeatures())
        {
            var name = feature.GetType().FullName;
            if (UnwantedFeatures.Contains(name) && feature.enabled)
            {
                feature.enabled = false;
                Debug.Log($"[JarvisSetup] disabled OpenXR feature {name}");
            }
            if (WantedFeatures.Contains(name) && !feature.enabled)
            {
                feature.enabled = true;
                Debug.Log($"[JarvisSetup] enabled OpenXR feature {name}");
            }
        }
        var missing = WantedFeatures.Where(w => settings.GetFeatures().All(f => f.GetType().FullName != w)).ToList();
        if (missing.Count > 0)
            Debug.LogWarning("[JarvisSetup] OpenXR features not found: " + string.Join(", ", missing));
        EditorUtility.SetDirty(settings);
    }

    static void ConfigureMetaProject()
    {
        var config = OVRProjectConfig.CachedProjectConfig;
        config.targetDeviceTypes = new List<OVRProjectConfig.DeviceType>
            { OVRProjectConfig.DeviceType.Quest3, OVRProjectConfig.DeviceType.Quest3S };
        config.handTrackingSupport = OVRProjectConfig.HandTrackingSupport.ControllersAndHands;
        config.insightPassthroughSupport = OVRProjectConfig.FeatureSupport.Required;   // mixed reality, always
        config.sceneSupport = OVRProjectConfig.FeatureSupport.Supported;               // desk anchoring (MRUK)
        config.anchorSupport = OVRProjectConfig.AnchorSupport.Enabled;                 // remembered desk/canvas spots
        // Walk the whole apartment (Jack, 2026-10-26: "walking over to my printers and hitting the wall"):
        // a passthrough app may hide the Guardian boundary -- he sees his real walls (RoomScale.cs).
        config.boundaryVisibilitySupport = OVRProjectConfig.FeatureSupport.Supported;
        // Meta's build copies a network security config into the APK that forbids all plain HTTP;
        // ours allows it to Jarvis's Tailscale address only (the tunnel encrypts it).
        config.requiresSystemKeyboard = true;                                          // typing into the PC desktop
        config.enableNSCConfig = true;
        config.securityXmlPath = "Assets/Jarvis/network_sec_config.xml";
        OVRProjectConfig.CommitProjectConfig(config);
        Debug.Log("[JarvisSetup] Meta project config committed");
    }

    /// Meta's own Project Setup Tool, "Fix All" -- everything it knows a Quest build needs.
    static void RunMetaFixes()
    {
        var fix = typeof(OVRProjectSetup).GetMethod("FixTasks", BindingFlags.NonPublic | BindingFlags.Static);
        if (fix == null)
        {
            Debug.LogWarning("[JarvisSetup] OVRProjectSetup.FixTasks not found; skipping Meta fixes");
            return;
        }
        var ps = fix.GetParameters();
        var args = new object[ps.Length];
        args[0] = BuildTargetGroup.Android;
        for (var i = 1; i < ps.Length; i++)
        {
            if (ps[i].Name == "logMessages") args[i] = Enum.ToObject(ps[i].ParameterType, 3);   // All
            else if (ps[i].Name == "blocking") args[i] = true;
            else args[i] = ps[i].HasDefaultValue ? ps[i].DefaultValue : null;
        }
        // Fixes can unlock further fixes (enabling a feature surfaces its own requirements).
        for (var pass = 0; pass < 3; pass++)
            fix.Invoke(null, args);
        Debug.Log("[JarvisSetup] Meta project setup fixes applied");
    }

    /// Writes Meta's setup report (what's still outstanding) next to the given -reportFile.
    public static void Report() => OVRProjectSetupCLI.GenerateProjectSetupReport();
}
