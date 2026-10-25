package com.swayze.jarvis;

import android.app.Activity;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.view.Surface;

import androidx.media3.common.MediaItem;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.Player;
import androidx.media3.datasource.DefaultHttpDataSource;
import androidx.media3.exoplayer.DefaultLoadControl;
import androidx.media3.exoplayer.ExoPlayer;
import androidx.media3.exoplayer.source.ProgressiveMediaSource;
import androidx.media3.extractor.DefaultExtractorsFactory;
import androidx.media3.extractor.ts.DefaultTsPayloadReaderFactory;

/**
 * The headset's video player (VideoScreen.cs): ExoPlayer drawing into the compositor layer's surface.
 *
 * It replaced Android's MediaPlayer, which waited about 7.5 s of buffered *time* before starting a
 * live channel no matter how fast the bytes came (measured 2026-10-11; an 8 MB pre-roll changed
 * nothing). Here the start buffer is ours to set: half a second of video.
 *
 * Everything runs on the main looper (ExoPlayer wants one thread); Unity's thread only posts to it,
 * and reads the state it publishes.
 */
public class JarvisPlayer {
    private final Activity activity;
    private final Handler main = new Handler(Looper.getMainLooper());
    private ExoPlayer player;
    private volatile int state = 1;            // Player.STATE_IDLE 1, BUFFERING 2, READY 3, ENDED 4
    private volatile boolean playing, firstFrame;
    private volatile String error = "";
    private volatile long position, duration;
    private final Runnable poll = new Runnable() {
        @Override
        public void run() {
            if (player == null) return;
            position = player.getCurrentPosition();
            long d = player.getDuration();
            duration = d < 0 ? -1 : d;
            main.postDelayed(this, 250);
        }
    };

    public JarvisPlayer(Activity activity) {
        this.activity = activity;
    }

    public void open(final Surface surface, final String url, final boolean live) {
        main.post(() -> {
            stop();
            error = "";
            firstFrame = false;
            DefaultLoadControl load = new DefaultLoadControl.Builder()
                    .setBufferDurationsMs(live ? 2000 : 3000, 30000, 500, 1500)
                    .build();
            DefaultExtractorsFactory extractors = new DefaultExtractorsFactory()
                    .setTsExtractorFlags(DefaultTsPayloadReaderFactory.FLAG_ALLOW_NON_IDR_KEYFRAMES);
            DefaultHttpDataSource.Factory http = new DefaultHttpDataSource.Factory()
                    .setConnectTimeoutMs(10000)
                    .setReadTimeoutMs(30000)
                    .setAllowCrossProtocolRedirects(true);
            player = new ExoPlayer.Builder(activity)
                    .setLoadControl(load)
                    .setLooper(Looper.getMainLooper())
                    .build();
            player.setVideoSurface(surface);
            player.addListener(new Player.Listener() {
                @Override
                public void onPlaybackStateChanged(int s) {
                    state = s;
                }

                @Override
                public void onIsPlayingChanged(boolean p) {
                    playing = p;
                }

                @Override
                public void onRenderedFirstFrame() {
                    firstFrame = true;
                }

                @Override
                public void onPlayerError(PlaybackException e) {
                    error = e.getErrorCodeName();
                }
            });
            player.setMediaSource(new ProgressiveMediaSource.Factory(http, extractors)
                    .createMediaSource(MediaItem.fromUri(Uri.parse(url))));
            player.prepare();
            player.setPlayWhenReady(true);
            main.post(poll);
        });
    }

    public void setPlaying(final boolean play) {
        main.post(() -> { if (player != null) player.setPlayWhenReady(play); });
    }

    public void seekTo(final long ms) {
        main.post(() -> { if (player != null) player.seekTo(ms); });
    }

    public void setVolume(final float volume) {
        main.post(() -> { if (player != null) player.setVolume(volume); });
    }

    /** state, playing, first frame shown, position ms, duration ms (-1 live), error -- one per line. */
    public String state() {
        return state + "\n" + playing + "\n" + firstFrame + "\n" + position + "\n" + duration + "\n" + error;
    }

    public void release() {
        main.post(this::stop);
    }

    private void stop() {
        main.removeCallbacks(poll);
        if (player != null) {
            player.release();
            player = null;
        }
        state = 1;
        playing = false;
    }
}
