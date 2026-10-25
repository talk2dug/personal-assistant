package com.swayze.jarvis;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioPlaybackCaptureConfiguration;
import android.media.AudioRecord;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.media.MediaMuxer;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.util.Log;
import android.view.Surface;

import java.io.File;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * The recording itself: the compositor's view -> H.264, Jarvis's audio (playback capture) mixed
 * with Jack's mic -> AAC, both into one MP4. Runs as a mediaProjection foreground service, which
 * Android 14 requires before the capture token can be used.
 */
public class JarvisRecorderService extends Service {
    private static final String TAG = "JarvisRecorder";
    static final int W = 1920, H = 1080, FPS = 30, RATE = 16000;
    static volatile JarvisRecorderService current;

    private MediaProjection projection;
    private VirtualDisplay display;
    private MediaCodec video, audio;
    private AudioRecord playback;
    private MediaMuxer muxer;
    private String path;
    private int videoTrack = -1, audioTrack = -1;
    private boolean muxing, finished;
    private long t0Us, lastVideoPts = -1, lastAudioPts = -1;
    private volatile boolean stopping;
    private Thread videoThread, audioThread;
    private final Object mux = new Object();
    private final List<Object[]> pending = new ArrayList<>();   // samples that arrive before the muxer starts

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("rec", "Recording", NotificationManager.IMPORTANCE_LOW));
        Notification n = new Notification.Builder(this, "rec")
                .setContentTitle("Jarvis is recording")
                .setSmallIcon(android.R.drawable.presence_video_online)
                .build();
        startForeground(7, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
        try {
            begin(intent.getIntExtra("code", 0), intent.getParcelableExtra("data"), intent.getStringExtra("path"));
            current = this;
            JarvisRecorder.status = "recording";
        } catch (Exception e) {
            Log.e(TAG, "couldn't start", e);
            JarvisRecorder.status = "failed: " + e.getMessage();
            release();
            stopSelf();
        }
        return START_NOT_STICKY;
    }

    private void begin(int code, Intent data, String path) throws Exception {
        this.path = path;
        MediaProjectionManager mpm = getSystemService(MediaProjectionManager.class);
        projection = mpm.getMediaProjection(code, data);
        projection.registerCallback(new MediaProjection.Callback() {
            @Override
            public void onStop() {
                finish();                                 // another capture took over, or the system ended it
            }
        }, new Handler(Looper.getMainLooper()));

        MediaFormat vf = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, W, H);
        vf.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface);
        vf.setInteger(MediaFormat.KEY_BIT_RATE, 10_000_000);
        vf.setInteger(MediaFormat.KEY_FRAME_RATE, FPS);
        vf.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 2);
        video = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
        video.configure(vf, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        Surface surface = video.createInputSurface();
        video.start();

        MediaFormat af = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, RATE, 1);
        af.setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC);
        af.setInteger(MediaFormat.KEY_BIT_RATE, 64_000);
        af.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384);
        audio = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC);
        audio.configure(af, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        audio.start();

        try {
            AudioPlaybackCaptureConfiguration cap = new AudioPlaybackCaptureConfiguration.Builder(projection)
                    .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                    .addMatchingUsage(AudioAttributes.USAGE_GAME)
                    .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                    .build();
            playback = new AudioRecord.Builder()
                    .setAudioFormat(new AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setSampleRate(RATE).setChannelMask(AudioFormat.CHANNEL_IN_MONO).build())
                    .setBufferSizeInBytes(RATE)
                    .setAudioPlaybackCaptureConfig(cap)
                    .build();
            playback.startRecording();
        } catch (Exception e) {
            Log.w(TAG, "no playback capture (mic only): " + e.getMessage());
            playback = null;
        }

        muxer = new MediaMuxer(path, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4);
        t0Us = System.nanoTime() / 1000;
        display = projection.createVirtualDisplay("JarvisRecording", W, H, 320,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, surface, null, null);
        videoThread = new Thread(this::videoLoop, "jarvis-rec-video");
        audioThread = new Thread(this::audioLoop, "jarvis-rec-audio");
        videoThread.start();
        audioThread.start();
        Log.i(TAG, "recording " + W + "x" + H + " to " + path + (playback == null ? " (mic only)" : ""));
    }

    // --- video: the encoder reads the capture surface; we only drain it ----------------------------

    private void videoLoop() {
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        boolean eosSent = false;
        while (true) {
            if (stopping && !eosSent) {
                video.signalEndOfInputStream();
                eosSent = true;
            }
            if (drain(video, info, true)) return;
        }
    }

    // --- audio: Jarvis's sound plus Jack's mic, mixed, paced by the playback capture ------------------

    private void audioLoop() {
        short[] buf = new short[1024];
        short[] micBuf = null;
        int micPos = 0;
        long samples = 0;
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        while (true) {
            boolean last = stopping;
            int n;
            if (playback != null) {
                n = playback.read(buf, 0, buf.length);
                if (n <= 0) continue;
            } else {
                long due = t0Us + samples * 1_000_000L / RATE;
                long wait = due - System.nanoTime() / 1000;
                if (wait > 0 && !last) {
                    try { Thread.sleep(Math.max(1, wait / 1000)); } catch (InterruptedException ignored) { }
                    continue;
                }
                n = buf.length;
                Arrays.fill(buf, (short) 0);
            }
            for (int i = 0; i < n; i++) {
                if (micBuf == null || micPos >= micBuf.length) {
                    micBuf = JarvisRecorder.mic.poll();
                    micPos = 0;
                    if (micBuf == null) break;
                    JarvisRecorder.micQueued.addAndGet(-micBuf.length);
                }
                int s = buf[i] + micBuf[micPos++];
                buf[i] = (short) Math.max(-32768, Math.min(32767, s));
            }
            int idx = audio.dequeueInputBuffer(10_000);
            if (idx >= 0) {
                ByteBuffer in = audio.getInputBuffer(idx);
                in.clear();
                in.order(ByteOrder.nativeOrder());
                int count = Math.min(n, in.remaining() / 2);
                in.asShortBuffer().put(buf, 0, count);
                audio.queueInputBuffer(idx, 0, count * 2, samples * 1_000_000L / RATE,
                        last ? MediaCodec.BUFFER_FLAG_END_OF_STREAM : 0);
                samples += count;
            }
            if (drain(audio, info, false) || (last && idx >= 0 && drainToEnd(audio, info))) return;
        }
    }

    private boolean drainToEnd(MediaCodec codec, MediaCodec.BufferInfo info) {
        long until = System.currentTimeMillis() + 2000;
        while (System.currentTimeMillis() < until)
            if (drain(codec, info, false)) return true;
        return true;
    }

    /** Moves encoded output to the muxer. True at end of stream. */
    private boolean drain(MediaCodec codec, MediaCodec.BufferInfo info, boolean isVideo) {
        while (true) {
            int i = codec.dequeueOutputBuffer(info, 10_000);
            if (i == MediaCodec.INFO_TRY_AGAIN_LATER) return false;
            if (i == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                addTrack(isVideo, codec.getOutputFormat());
                continue;
            }
            if (i < 0) continue;
            ByteBuffer out = codec.getOutputBuffer(i);
            boolean eos = (info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0;
            if ((info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0 && info.size > 0 && out != null)
                write(isVideo, out, info);
            codec.releaseOutputBuffer(i, false);
            if (eos) return true;
        }
    }

    private void addTrack(boolean isVideo, MediaFormat format) {
        synchronized (mux) {
            if (isVideo) videoTrack = muxer.addTrack(format);
            else audioTrack = muxer.addTrack(format);
            if (videoTrack >= 0 && audioTrack >= 0 && !muxing) {
                muxer.start();
                muxing = true;
                for (Object[] p : pending) writeNow((Boolean) p[0], (ByteBuffer) p[1], (MediaCodec.BufferInfo) p[2]);
                pending.clear();
            }
        }
    }

    private void write(boolean isVideo, ByteBuffer out, MediaCodec.BufferInfo info) {
        MediaCodec.BufferInfo copy = new MediaCodec.BufferInfo();
        long pts = Math.max(0, isVideo ? info.presentationTimeUs - t0Us : info.presentationTimeUs);
        synchronized (mux) {
            if (muxing) {
                copy.set(info.offset, info.size, pts, info.flags);
                writeNow(isVideo, out, copy);
                return;
            }
            copy.set(0, info.size, pts, info.flags);
            ByteBuffer keep = ByteBuffer.allocate(info.size);
            out.position(info.offset);
            out.limit(info.offset + info.size);
            keep.put(out);
            keep.flip();
            pending.add(new Object[]{isVideo, keep, copy});
        }
    }

    private void writeNow(boolean isVideo, ByteBuffer data, MediaCodec.BufferInfo info) {
        long last = isVideo ? lastVideoPts : lastAudioPts;
        if (info.presentationTimeUs <= last) info.presentationTimeUs = last + 1;
        if (isVideo) lastVideoPts = info.presentationTimeUs;
        else lastAudioPts = info.presentationTimeUs;
        muxer.writeSampleData(isVideo ? videoTrack : audioTrack, data, info);
    }

    // --- stopping ---------------------------------------------------------------------------------

    /** Finish the file and stop. Safe to call more than once, from any thread. */
    void finish() {
        synchronized (this) {
            if (finished) return;
            finished = true;
        }
        new Thread(() -> {
            stopping = true;
            try {
                if (videoThread != null) videoThread.join(4000);
                if (audioThread != null) audioThread.join(4000);
            } catch (InterruptedException ignored) { }
            boolean ok;
            synchronized (mux) {
                ok = muxing;
            }
            release();
            current = null;
            if (ok) {
                JarvisRecorder.status = "saved:" + path;
                Log.i(TAG, "saved " + path + " (" + new File(path).length() + " bytes)");
            } else {
                new File(path).delete();
                JarvisRecorder.status = "failed: nothing was recorded";
            }
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        }, "jarvis-rec-stop").start();
    }

    private void release() {
        try { if (display != null) display.release(); } catch (Exception ignored) { }
        try { if (playback != null) { playback.stop(); playback.release(); } } catch (Exception ignored) { }
        try { if (video != null) { video.stop(); video.release(); } } catch (Exception ignored) { }
        try { if (audio != null) { audio.stop(); audio.release(); } } catch (Exception ignored) { }
        synchronized (mux) {
            try { if (muxer != null) { if (muxing) muxer.stop(); muxer.release(); } } catch (Exception e) {
                Log.w(TAG, "muxer stop: " + e.getMessage());
            }
        }
        try { if (projection != null) projection.stop(); } catch (Exception ignored) { }
        display = null;
        playback = null;
        video = audio = null;
        muxer = null;
        projection = null;
    }

    @Override
    public void onDestroy() {
        finish();
        super.onDestroy();
    }
}
