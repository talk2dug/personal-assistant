// The headset microphone as 16 kHz mono 16-bit PCM, in 20 ms frames -- exactly what Jarvis's live
// voice endpoint expects, so nothing is resampled on either side.
//
// Android's AudioRecord is used directly (through JNI) rather than Unity's Microphone class for
// one reason: the VOICE_COMMUNICATION source plus the platform echo canceller. Jarvis's voice comes
// out of the headset speakers an inch from the mic; without echo cancellation he hears himself,
// takes it for Jack talking over him, and stops mid-sentence.
using System;
using System.Threading;
using UnityEngine;

public class MicStreamer : IDisposable
{
    public const int SampleRate = 16000;
    const int Frame = 320;                       // 20 ms
    const int SourceVoiceCommunication = 7;      // MediaRecorder.AudioSource.VOICE_COMMUNICATION
    const int ChannelInMono = 16;                // AudioFormat.CHANNEL_IN_MONO
    const int EncodingPcm16 = 2;                 // AudioFormat.ENCODING_PCM_16BIT

    /// Called on the capture thread with each frame (little-endian PCM16).
    public Action<byte[]> OnFrame;
    public float Level { get; private set; }     // recent RMS, 0..1
    public string Error { get; private set; }
    public bool EchoCancel { get; private set; }
    public bool Running => _run;

    Thread _thread;
    volatile bool _run;

    public void Start()
    {
        if (_run) return;
        Error = null;
        _run = true;
        _thread = new Thread(Loop) { IsBackground = true, Name = "jarvis-mic" };
        _thread.Start();
    }

    public void Stop() => _run = false;

    void Loop()
    {
#if UNITY_ANDROID && !UNITY_EDITOR
        AndroidJNI.AttachCurrentThread();
        AndroidJavaObject rec = null, aec = null, ns = null;
        IntPtr array = IntPtr.Zero;
        try
        {
            int min;
            using (var c = new AndroidJavaClass("android.media.AudioRecord"))
                min = c.CallStatic<int>("getMinBufferSize", SampleRate, ChannelInMono, EncodingPcm16);
            rec = new AndroidJavaObject("android.media.AudioRecord", SourceVoiceCommunication, SampleRate,
                ChannelInMono, EncodingPcm16, Math.Max(min, Frame * 2) * 4);
            if (rec.Call<int>("getState") != 1)
                throw new Exception("microphone unavailable (is the RECORD_AUDIO permission granted?)");
            var session = rec.Call<int>("getAudioSessionId");
            aec = Effect("android.media.audiofx.AcousticEchoCanceler", session);
            ns = Effect("android.media.audiofx.NoiseSuppressor", session);
            EchoCancel = aec != null;
            Debug.Log($"[Jarvis] mic open: echo canceller={aec != null}, noise suppressor={ns != null}");
            rec.Call("startRecording");

            var recPtr = rec.GetRawObject();
            var cls = AndroidJNI.GetObjectClass(recPtr);
            var read = AndroidJNI.GetMethodID(cls, "read", "([SII)I");
            var local = AndroidJNI.NewShortArray(Frame);
            array = AndroidJNI.NewGlobalRef(local);
            AndroidJNI.DeleteLocalRef(local);
            var args = new jvalue[3];
            args[0].l = array;
            args[1].i = 0;
            args[2].i = Frame;

            while (_run)
            {
                var n = AndroidJNI.CallIntMethod(recPtr, read, args);
                if (n <= 0)
                {
                    Thread.Sleep(5);
                    continue;
                }
                var samples = AndroidJNI.FromShortArray(array);
                var bytes = new byte[n * 2];
                Buffer.BlockCopy(samples, 0, bytes, 0, n * 2);
                double sum = 0;
                for (var i = 0; i < n; i++) sum += (double)samples[i] * samples[i];
                Level = Mathf.Lerp(Level, (float)Math.Sqrt(sum / n) / 32768f, 0.3f);
                OnFrame?.Invoke(bytes);
            }
            rec.Call("stop");
        }
        catch (Exception e)
        {
            Error = e.Message;
            Debug.LogWarning("[Jarvis] microphone: " + e.Message);
        }
        finally
        {
            if (array != IntPtr.Zero) AndroidJNI.DeleteGlobalRef(array);
            Release(aec);
            Release(ns);
            Release(rec);
            _run = false;
            AndroidJNI.DetachCurrentThread();
        }
#else
        Error = "the microphone stream only runs on the headset";
        _run = false;
#endif
    }

#if UNITY_ANDROID && !UNITY_EDITOR
    static AndroidJavaObject Effect(string className, int session)
    {
        try
        {
            using (var c = new AndroidJavaClass(className))
            {
                if (!c.CallStatic<bool>("isAvailable")) return null;
                var effect = c.CallStatic<AndroidJavaObject>("create", session);
                effect?.Call<int>("setEnabled", true);
                return effect;
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning($"[Jarvis] {className} unavailable: {e.Message}");
            return null;
        }
    }

    static void Release(AndroidJavaObject o)
    {
        if (o == null) return;
        try { o.Call("release"); } catch { }
        o.Dispose();
    }
#endif

    public void Dispose() => Stop();
}
