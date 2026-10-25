package com.swayze.jarvis;

import android.app.Activity;
import android.content.Intent;

import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Recording what Jack sees in the headset -- the room through passthrough plus everything Jarvis
 * draws -- with his voice and Jarvis's (HeadsetRecorder.cs). Jack, 2026-10-25: "lets add screen
 * recording".
 *
 * Horizon OS hands MediaProjection the compositor's own output, so the capture includes the
 * passthrough room, which an app can't draw itself. Android 14 wants consent per session and a
 * mediaProjection foreground service: JarvisCaptureActivity asks, JarvisRecorderService records.
 * This class is the face C# talks to.
 */
public class JarvisRecorder {
    /** "", "consent", "recording", "saved:<path>", "failed: why". Polled from C#. */
    static volatile String status = "";
    static final ConcurrentLinkedQueue<short[]> mic = new ConcurrentLinkedQueue<>();
    static final AtomicInteger micQueued = new AtomicInteger();

    public static String status() {
        return status;
    }

    public static boolean recording() {
        return JarvisRecorderService.current != null;
    }

    public static void start(Activity activity, String path) {
        if (recording()) return;
        mic.clear();
        micQueued.set(0);
        status = "consent";
        Intent ask = new Intent(activity, JarvisCaptureActivity.class).putExtra("path", path);
        activity.startActivity(ask);
    }

    public static void stop() {
        JarvisRecorderService s = JarvisRecorderService.current;
        if (s != null) s.finish();
    }

    /** His voice, from the conversation mic (16 kHz mono PCM16 little-endian), mixed into the recording. */
    public static void pushMic(byte[] pcm) {
        if (!recording() || pcm == null) return;
        if (micQueued.get() > 16000) return;               // half a second behind: drop rather than drift
        short[] s = new short[pcm.length / 2];
        for (int i = 0; i < s.length; i++) s[i] = (short) ((pcm[2 * i] & 0xff) | (pcm[2 * i + 1] << 8));
        mic.add(s);
        micQueued.addAndGet(s.length);
    }
}
