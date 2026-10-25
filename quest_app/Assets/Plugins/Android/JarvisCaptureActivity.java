package com.swayze.jarvis;

import android.app.Activity;
import android.content.Intent;
import android.media.projection.MediaProjectionManager;
import android.os.Bundle;

/**
 * Invisible: asks for screen-capture consent (the system's own prompt) and hands the answer to
 * JarvisRecorderService. Unity's activity can't receive an activity result, so this one does.
 */
public class JarvisCaptureActivity extends Activity {
    private String path;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        path = getIntent().getStringExtra("path");
        MediaProjectionManager mpm = getSystemService(MediaProjectionManager.class);
        startActivityForResult(mpm.createScreenCaptureIntent(), 1);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (resultCode == RESULT_OK && data != null) {
            Intent run = new Intent(this, JarvisRecorderService.class)
                    .putExtra("code", resultCode)
                    .putExtra("data", data)
                    .putExtra("path", path);
            startForegroundService(run);
        } else {
            JarvisRecorder.status = "failed: not allowed to record";
        }
        finish();
    }
}
