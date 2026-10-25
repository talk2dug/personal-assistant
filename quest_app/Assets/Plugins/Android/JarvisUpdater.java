package com.swayze.jarvis;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * Installs a new build of Jarvis over the old one (AppUpdater.cs), so the headset can be updated
 * from the office over Tailscale with no cable and no adb.
 *
 * A PackageInstaller session rather than an "open this APK" intent: no FileProvider, and on
 * Android 12+ an app updating itself can ask for no confirmation (USER_ACTION_NOT_REQUIRED, with
 * UPDATE_PACKAGES_WITHOUT_USER_ACTION). If the headset still wants a tap, the system's own install
 * dialog is shown instead. Either way the install kills this process; Jack reopens Jarvis.
 */
public class JarvisUpdater {
    private static final String TAG = "JarvisUpdater";
    private static final String ACTION = "com.swayze.jarvis.UPDATE_STATUS";
    private static volatile String status = "";
    private static boolean registered;

    /** "", "installing", "confirm", "done", or "failed: why". Polled from C#. */
    public static String status() {
        return status;
    }

    public static long installedVersion(Activity activity) {
        try {
            return activity.getPackageManager().getPackageInfo(activity.getPackageName(), 0).getLongVersionCode();
        } catch (PackageManager.NameNotFoundException e) {
            return 0;
        }
    }

    /** False until "install unknown apps" is allowed for Jarvis (appops REQUEST_INSTALL_PACKAGES). */
    public static boolean canInstall(Activity activity) {
        return activity.getPackageManager().canRequestPackageInstalls();
    }

    public static void install(final Activity activity, final String apkPath) {
        status = "installing";
        new Thread(() -> {
            try {
                register(activity);
                PackageInstaller installer = activity.getPackageManager().getPackageInstaller();
                PackageInstaller.SessionParams params =
                        new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
                params.setAppPackageName(activity.getPackageName());
                if (Build.VERSION.SDK_INT >= 31)
                    params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
                int id = installer.createSession(params);
                try (PackageInstaller.Session session = installer.openSession(id)) {
                    File apk = new File(apkPath);
                    try (InputStream in = new FileInputStream(apk);
                         OutputStream out = session.openWrite("jarvis.apk", 0, apk.length())) {
                        byte[] buf = new byte[1 << 20];
                        int n;
                        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                        session.fsync(out);
                    }
                    Intent done = new Intent(ACTION).setPackage(activity.getPackageName());
                    PendingIntent pending = PendingIntent.getBroadcast(activity, id, done,
                            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
                    Log.i(TAG, "committing session " + id + " (" + apk.length() + " bytes)");
                    session.commit(pending.getIntentSender());
                }
            } catch (Exception e) {
                Log.e(TAG, "install failed", e);
                status = "failed: " + e.getMessage();
            }
        }).start();
    }

    private static synchronized void register(Activity activity) {
        if (registered) return;
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                int code = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
                String message = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
                Log.i(TAG, "install status " + code + ": " + message);
                if (code == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                    Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
                    if (confirm != null) {
                        confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        context.startActivity(confirm);
                    }
                    status = "confirm";
                } else if (code == PackageInstaller.STATUS_SUCCESS) {
                    status = "done";
                } else {
                    status = "failed: " + (message == null ? ("status " + code) : message);
                }
            }
        };
        activity.getApplicationContext().registerReceiver(receiver, new IntentFilter(ACTION),
                Context.RECEIVER_NOT_EXPORTED);
        registered = true;
    }
}
