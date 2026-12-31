package network.artcoin.wallet;

import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.hardware.biometrics.BiometricPrompt;
import android.os.Build;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.Looper;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyPermanentlyInvalidatedException;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.nio.charset.Charset;
import java.security.KeyStore;
import java.util.concurrent.Executor;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Unlocking with a fingerprint: the wallet password, encrypted with a key that never leaves the phone's Keystore and that works
 * once per accepted fingerprint. A fingerprint added later destroys the key; the password still opens the wallet.
 */
final class Fingerprint {
    interface Done {
        /** error is "" on success and when the user cancelled (then password is null too). */
        void done(String password, String error);
    }

    private static final String KEY = "unlock", STORE = "AndroidKeyStore", ALGORITHM = "AES/GCM/NoPadding";
    private static final Charset UTF8 = Charset.forName("UTF-8");
    private final Activity app;
    private final SharedPreferences saved;
    private boolean open;

    Fingerprint(Activity a) {
        app = a;
        saved = a.getSharedPreferences("fingerprint", Context.MODE_PRIVATE);
    }

    /** none: this phone cannot do it; off; on */
    String state() {
        KeyguardManager k = (KeyguardManager) app.getSystemService(Context.KEYGUARD_SERVICE);
        if (Build.VERSION.SDK_INT < 28 || !k.isDeviceSecure()
                || !app.getPackageManager().hasSystemFeature(PackageManager.FEATURE_FINGERPRINT)) return "none";
        return saved.contains("data") ? "on" : "off";
    }

    void forget() {
        saved.edit().clear().commit();
        try {
            KeyStore ks = KeyStore.getInstance(STORE);
            ks.load(null);
            ks.deleteEntry(KEY);
        } catch (Exception e) {
            // without the saved text the key is of no use
        }
    }

    void save(final String password, final Done to) {
        try {
            forget();
            KeyGenerator g = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
            g.init(new KeyGenParameterSpec.Builder(KEY, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256).setUserAuthenticationRequired(true).build());
            Cipher c = Cipher.getInstance(ALGORITHM);
            c.init(Cipher.ENCRYPT_MODE, g.generateKey());
            ask("Turn on fingerprint unlock", c, new Use() {
                @Override
                public String with(Cipher ok) throws Exception {
                    byte[] data = ok.doFinal(password.getBytes(UTF8));
                    saved.edit().putString("iv", Base64.encodeToString(ok.getIV(), Base64.NO_WRAP))
                            .putString("data", Base64.encodeToString(data, Base64.NO_WRAP)).commit();
                    return "";
                }
            }, to);
        } catch (Exception e) {
            to.done(null, "Add a fingerprint in the phone's settings first");
        }
    }

    void load(Done to) {
        try {
            KeyStore ks = KeyStore.getInstance(STORE);
            ks.load(null);
            Cipher c = Cipher.getInstance(ALGORITHM);
            c.init(Cipher.DECRYPT_MODE, (SecretKey) ks.getKey(KEY, null), new GCMParameterSpec(128, Base64.decode(saved.getString("iv", ""), Base64.NO_WRAP)));
            ask("Unlock ArtCoin Wallet", c, new Use() {
                @Override
                public String with(Cipher ok) throws Exception {
                    return new String(ok.doFinal(Base64.decode(saved.getString("data", ""), Base64.NO_WRAP)), UTF8);
                }
            }, to);
        } catch (KeyPermanentlyInvalidatedException e) {
            forget();
            to.done(null, "The phone's fingerprints changed. Enter the password, then turn fingerprint unlock on again in Settings.");
        } catch (Exception e) {
            to.done(null, "The fingerprint cannot be used now. Enter the password.");
        }
    }

    private interface Use {
        String with(Cipher c) throws Exception;
    }

    private void ask(String title, Cipher c, final Use use, final Done to) {
        if (open) return;
        open = true;
        final Handler main = new Handler(Looper.getMainLooper());
        Executor on = new Executor() {
            @Override
            public void execute(Runnable r) {
                main.post(r);
            }
        };
        new BiometricPrompt.Builder(app).setTitle(title)
                .setNegativeButton("Use password", on, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        open = false;
                        to.done(null, "");
                    }
                }).build()
                .authenticate(new BiometricPrompt.CryptoObject(c), new CancellationSignal(), on, new BiometricPrompt.AuthenticationCallback() {
                    @Override
                    public void onAuthenticationError(int code, CharSequence text) {
                        open = false;
                        boolean cancelled = code == 5 || code == 10 || code == 13;      // by the system, by the user, "Use password"
                        to.done(null, cancelled ? "" : String.valueOf(text));
                    }

                    @Override
                    public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult r) {
                        open = false;
                        try {
                            to.done(use.with(r.getCryptoObject().getCipher()), "");
                        } catch (Exception e) {
                            to.done(null, "The fingerprint cannot be used now. Enter the password.");
                        }
                    }
                });
    }
}
