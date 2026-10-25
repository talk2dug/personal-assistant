package com.swayze.jarvis;

import android.app.Activity;
import android.app.Presentation;
import android.content.Context;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.KeyCharacterMap;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.Surface;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * A web browser inside Jarvis's own space (BrowserScreen.cs).
 *
 * Jack, 2026-10-11: "what if we put the video streaming in browser window that jarvis opens like an
 * iFrame kinda thing". An app window opened over Jarvis takes the hands and the headset won't share
 * them; a page Jarvis draws itself leaves them with Jarvis.
 *
 * A WebView can't draw into a Unity texture directly, so it lives on a private VirtualDisplay whose
 * surface is the Meta compositor layer BrowserScreen shows (the same kind of layer the video player
 * uses). The pointer comes in as touchscreen events -- tap to click, drag to scroll, like a tablet.
 * Only protected-media (DRM) permission is ever granted to a page; camera and microphone never are.
 */
public class JarvisWebView {
    private final Activity activity;
    private VirtualDisplay display;
    private Presentation presentation;
    private WebView web;
    private int width, height;
    private long downTime;
    private volatile String title = "", url = "", error = "";
    private volatile int progress = 0;
    private volatile boolean drm = false;

    public JarvisWebView(Activity activity) {
        this.activity = activity;
    }

    public void open(final Surface surface, final int w, final int h, final int dpi, final String startUrl,
                     final String userAgent) {
        width = w;
        height = h;
        activity.runOnUiThread(() -> {
            try {
                DisplayManager dm = (DisplayManager) activity.getSystemService(Context.DISPLAY_SERVICE);
                display = dm.createVirtualDisplay("jarvis-browser", w, h, dpi, surface,
                        DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY
                                | DisplayManager.VIRTUAL_DISPLAY_FLAG_PRESENTATION);
                presentation = new Presentation(activity, display.getDisplay());
                // Unity's activity runs with hardware acceleration off; a page needs it (video
                // especially), and a window may turn it on for itself.
                presentation.getWindow().setFlags(WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED,
                        WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED);
                web = new WebView(presentation.getContext());
                WebSettings s = web.getSettings();
                s.setJavaScriptEnabled(true);
                s.setDomStorageEnabled(true);
                s.setMediaPlaybackRequiresUserGesture(false);
                s.setLoadWithOverviewMode(true);
                s.setUseWideViewPort(true);
                s.setSupportZoom(true);
                s.setBuiltInZoomControls(true);
                s.setDisplayZoomControls(false);
                if (userAgent != null && !userAgent.isEmpty()) s.setUserAgentString(userAgent);
                CookieManager.getInstance().setAcceptCookie(true);
                CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
                web.setWebViewClient(new WebViewClient() {
                    @Override
                    public void onPageFinished(WebView v, String u) {
                        url = u;
                        title = v.getTitle() == null ? "" : v.getTitle();
                    }

                    @Override
                    public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                        if (r.isForMainFrame()) error = String.valueOf(e.getDescription());
                    }

                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                        // Sites push "open in the app" links (intent://, market://); stay in the page.
                        String scheme = r.getUrl().getScheme();
                        return !("http".equals(scheme) || "https".equals(scheme));
                    }
                });
                web.setWebChromeClient(new WebChromeClient() {
                    @Override
                    public void onPermissionRequest(PermissionRequest req) {
                        for (String r : req.getResources()) {
                            if (PermissionRequest.RESOURCE_PROTECTED_MEDIA_ID.equals(r)) {
                                drm = true;
                                req.grant(new String[]{r});
                                return;
                            }
                        }
                        req.deny();
                    }

                    @Override
                    public void onProgressChanged(WebView v, int p) {
                        progress = p;
                    }

                    @Override
                    public void onReceivedTitle(WebView v, String t) {
                        title = t == null ? "" : t;
                    }
                });
                presentation.setContentView(web);
                presentation.show();
                web.requestFocus();
                web.loadUrl(startUrl);
            } catch (Throwable t) {
                error = t.toString();
            }
        });
    }

    /** action: 0 down, 1 up, 2 move (MotionEvent's own codes); x, y in 0..1 from the top left. */
    public void pointer(final int action, final float x, final float y) {
        activity.runOnUiThread(() -> {
            if (web == null) return;
            long now = SystemClock.uptimeMillis();
            if (action == MotionEvent.ACTION_DOWN) downTime = now;
            MotionEvent ev = MotionEvent.obtain(downTime, now, action, x * width, y * height, 0);
            ev.setSource(InputDevice.SOURCE_TOUCHSCREEN);
            web.dispatchTouchEvent(ev);
            ev.recycle();
            if (action == MotionEvent.ACTION_UP) web.requestFocus();
        });
    }

    /** A mouse wheel at (x, y): positive dy scrolls the page up. */
    public void scroll(final float x, final float y, final float dy) {
        activity.runOnUiThread(() -> {
            if (web == null) return;
            MotionEvent.PointerProperties[] props = {new MotionEvent.PointerProperties()};
            props[0].id = 0;
            props[0].toolType = MotionEvent.TOOL_TYPE_MOUSE;
            MotionEvent.PointerCoords[] coords = {new MotionEvent.PointerCoords()};
            coords[0].x = x * width;
            coords[0].y = y * height;
            coords[0].setAxisValue(MotionEvent.AXIS_VSCROLL, dy);
            long now = SystemClock.uptimeMillis();
            MotionEvent ev = MotionEvent.obtain(now, now, MotionEvent.ACTION_SCROLL, 1, props, coords,
                    0, 0, 1f, 1f, 0, 0, InputDevice.SOURCE_MOUSE, 0);
            web.dispatchGenericMotionEvent(ev);
            ev.recycle();
        });
    }

    public void text(final String s) {
        activity.runOnUiThread(() -> {
            if (web == null || s == null || s.isEmpty()) return;
            KeyEvent[] events = KeyCharacterMap.load(KeyCharacterMap.VIRTUAL_KEYBOARD).getEvents(s.toCharArray());
            if (events != null) {
                for (KeyEvent e : events) web.dispatchKeyEvent(e);
            } else {
                // Characters with no key on a virtual keyboard (accents, emoji): straight into the page.
                String quoted = org.json.JSONObject.quote(s);
                web.evaluateJavascript("document.execCommand('insertText', false, " + quoted + ")", null);
            }
        });
    }

    public void key(final int keyCode) {
        activity.runOnUiThread(() -> {
            if (web == null) return;
            web.dispatchKeyEvent(new KeyEvent(KeyEvent.ACTION_DOWN, keyCode));
            web.dispatchKeyEvent(new KeyEvent(KeyEvent.ACTION_UP, keyCode));
        });
    }

    public void load(final String u) {
        activity.runOnUiThread(() -> {
            if (web != null) {
                error = "";
                web.loadUrl(u);
            }
        });
    }

    public void back() {
        activity.runOnUiThread(() -> { if (web != null && web.canGoBack()) web.goBack(); });
    }

    public void forward() {
        activity.runOnUiThread(() -> { if (web != null && web.canGoForward()) web.goForward(); });
    }

    public void reload() {
        activity.runOnUiThread(() -> { if (web != null) web.reload(); });
    }

    /** Play or pause every video on the page ("pause" / "resume" by voice). */
    public void media(final boolean play) {
        activity.runOnUiThread(() -> {
            if (web == null) return;
            web.evaluateJavascript("document.querySelectorAll('video,audio').forEach(function(v){"
                    + (play ? "v.play()" : "v.pause()") + "})", null);
        });
    }

    /** Paused pages stop video and timers (headset off); resumed carries on. */
    public void pause(final boolean paused) {
        activity.runOnUiThread(() -> {
            if (web == null) return;
            if (paused) web.onPause(); else web.onResume();
        });
    }

    /** title, url, progress, error, whether a page asked for DRM -- one per line. */
    public String state() {
        return title + "\n" + url + "\n" + progress + "\n" + error + "\n" + drm;
    }

    public void close() {
        activity.runOnUiThread(() -> {
            if (web != null) {
                web.loadUrl("about:blank");
                web.destroy();
                web = null;
            }
            if (presentation != null) presentation.dismiss();
            presentation = null;
            if (display != null) display.release();
            display = null;
        });
    }
}
