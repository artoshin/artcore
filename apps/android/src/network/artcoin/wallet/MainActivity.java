package network.artcoin.wallet;

import android.Manifest;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipDescription;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.PersistableBundle;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import org.json.JSONObject;

/**
 * The ArtCoin wallet as an Android app: one WebView that shows the wallet's own files, packed in the APK, and nothing else.
 * The page lives at https://appassets.androidplatform.net/ (a name Google reserves for this; it never goes to the network), which
 * gives it a secure origin of its own for its encrypted storage. Every other address opens in the phone's browser.
 */
public class MainActivity extends Activity {
    static final String HOST = "appassets.androidplatform.net";
    static final String ORIGIN = "https://" + HOST + "/";
    private static final int ASK_CAMERA = 1;
    private WebView web;
    private final AtomicReference<String> link = new AtomicReference<>();   // read once by the page
    private Fingerprint finger;
    private PermissionRequest camera;                 // the page's request while Android asks the user

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.WHITE);
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);         // until the page says what it shows
        finger = new Fingerprint(this);
        web = new WebView(this);
        web.setBackgroundColor(Color.WHITE);
        web.setFilterTouchesWhenObscured(true);                              // no taps through another app's overlay
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setAllowFileAccessFromFileURLs(false);
        s.setAllowUniversalAccessFromFileURLs(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setGeolocationEnabled(false);
        s.setMediaPlaybackRequiresUserGesture(false);                         // the camera preview
        s.setSaveFormData(false);
        s.setSupportZoom(false);
        s.setTextZoom(100);
        CookieManager.getInstance().setAcceptCookie(false);
        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.addJavascriptInterface(new Bridge(), "ArtApp");
        setContentView(web);
        web.loadUrl(ORIGIN + "wallet.html");
        if (state == null) keepLink(getIntent());
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        keepLink(i);
    }

    /** An artcoin: payment request opened from another app. It only fills the Send form: the page checks it and the user confirms. */
    private void keepLink(Intent i) {
        String u = i != null && Intent.ACTION_VIEW.equals(i.getAction()) ? i.getDataString() : null;
        if (u != null && u.length() <= 2000 && u.regionMatches(true, 0, "artcoin:", 0, 8)) link.set(u);
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
    }

    @Override
    protected void onPause() {
        web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        web.destroy();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        web.evaluateJavascript("!!(window.artBack && artBack())", new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String handled) {
                if (!"true".equals(handled)) moveTaskToBack(true);
            }
        });
    }

    private void openOutside(String url) {
        Uri u = Uri.parse(url);
        if (!"https".equals(u.getScheme()) || HOST.equals(u.getHost())) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, u).addCategory(Intent.CATEGORY_BROWSABLE));
        } catch (ActivityNotFoundException e) {
            // no browser on this phone
        }
    }

    private final class Client extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
            Uri u = r.getUrl();
            if (!HOST.equals(u.getHost())) return null;                       // the node's API
            String p = u.getPath() == null ? "" : u.getPath();
            if (p.startsWith("/")) p = p.substring(1);
            Map<String, String> h = new HashMap<String, String>();
            h.put("Cache-Control", "no-store");
            h.put("X-Content-Type-Options", "nosniff");
            try {
                if (p.contains("..")) throw new IOException(p);
                InputStream in = getAssets().open("web/" + p);
                String type = type(p);
                return new WebResourceResponse(type, type.startsWith("image/") ? null : "utf-8", 200, "OK", h, in);
            } catch (IOException e) {
                return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", h, new ByteArrayInputStream(new byte[0]));
            }
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, String url) {
            if (url.startsWith(ORIGIN)) return false;
            openOutside(url);
            return true;
        }

        private String type(String p) {
            if (p.endsWith(".html")) return "text/html";
            if (p.endsWith(".js")) return "text/javascript";
            if (p.endsWith(".css")) return "text/css";
            if (p.endsWith(".png")) return "image/png";
            if (p.endsWith(".svg")) return "image/svg+xml";
            return "application/octet-stream";
        }
    }

    /** The QR scanner's camera, for our own page only: no microphone, nothing else. */
    private final class Chrome extends WebChromeClient {
        @Override
        public void onPermissionRequest(PermissionRequest r) {
            String[] want = r.getResources();
            if (!HOST.equals(r.getOrigin().getHost()) || want.length != 1 || !PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(want[0])) {
                r.deny();
            } else if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                r.grant(want);
            } else {
                if (camera != null) camera.deny();
                camera = r;
                requestPermissions(new String[] {Manifest.permission.CAMERA}, ASK_CAMERA);
            }
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest r) {
            if (r == camera) camera = null;
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        if (code != ASK_CAMERA || camera == null) return;
        PermissionRequest r = camera;
        camera = null;
        if (results.length == 1 && results[0] == PackageManager.PERMISSION_GRANTED) r.grant(r.getResources());
        else r.deny();
    }

    /** Called by app.js, the only page this WebView shows. */
    private final class Bridge {
        /** Fingerprint unlock: "none" (not possible on this phone), "off" or "on". */
        @JavascriptInterface
        public String bioState() {
            return finger.state();
        }

        /** Asks for the fingerprint, then answers with artBio(password or null, error): saves the password given, or reads the saved one. */
        @JavascriptInterface
        public void bio(final String password) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    Fingerprint.Done to = new Fingerprint.Done() {
                        @Override
                        public void done(String pw, String error) {
                            web.evaluateJavascript("artBio(" + (pw == null ? "null" : JSONObject.quote(pw)) + "," + JSONObject.quote(error) + ")", null);
                        }
                    };
                    if (password != null && password.length() > 0) finger.save(password, to);
                    else finger.load(to);
                }
            });
        }

        @JavascriptInterface
        public void bioOff() {
            finger.forget();
        }

        @JavascriptInterface
        public void share(final String text) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    startActivity(Intent.createChooser(new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text), null));
                }
            });
        }

        @JavascriptInterface
        public String link() {
            String u = link.getAndSet(null);
            return u == null ? "" : u;
        }

        @JavascriptInterface
        public void copy(String text, boolean secret) {
            ClipData c = ClipData.newPlainText("ArtCoin", text);
            if (secret) {                                                     // Android 13+: not shown in the clipboard preview
                PersistableBundle b = new PersistableBundle();
                b.putBoolean("android.content.extra.IS_SENSITIVE", true);
                setExtras(c.getDescription(), b);
            }
            ((ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE)).setPrimaryClip(c);
        }

        @JavascriptInterface
        public void open(final String url) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    openOutside(url);
                }
            });
        }

        /** No screenshots, screen recording or preview in the recent-apps list while a secret is on the screen. */
        @JavascriptInterface
        public void secure(final boolean on) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (on) getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
                    else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
                }
            });
        }
    }

    private static void setExtras(ClipDescription d, PersistableBundle b) {
        try {                                                                 // ClipDescription.setExtras is API 24
            ClipDescription.class.getMethod("setExtras", PersistableBundle.class).invoke(d, b);
        } catch (Exception e) {
            // an older Android: a plain copy
        }
    }
}
