package android.hardware.biometrics;

import android.content.Context;
import android.content.DialogInterface;
import android.os.CancellationSignal;
import java.util.concurrent.Executor;
import javax.crypto.Cipher;

/** The signatures of Android 9's class that Fingerprint.java uses, only to compile against an older android.jar. Not in the APK. */
public class BiometricPrompt {
    BiometricPrompt() { }

    public static class Builder {
        public Builder(Context c) { throw new RuntimeException(); }
        public Builder setTitle(CharSequence t) { throw new RuntimeException(); }
        public Builder setNegativeButton(CharSequence t, Executor e, DialogInterface.OnClickListener l) { throw new RuntimeException(); }
        public BiometricPrompt build() { throw new RuntimeException(); }
    }

    public static final class CryptoObject {
        public CryptoObject(Cipher c) { throw new RuntimeException(); }
        public Cipher getCipher() { throw new RuntimeException(); }
    }

    public static class AuthenticationResult {
        AuthenticationResult() { }
        public CryptoObject getCryptoObject() { throw new RuntimeException(); }
    }

    public abstract static class AuthenticationCallback {
        public AuthenticationCallback() { }
        public void onAuthenticationError(int code, CharSequence text) { }
        public void onAuthenticationSucceeded(AuthenticationResult r) { }
    }

    public void authenticate(CryptoObject o, CancellationSignal s, Executor e, AuthenticationCallback c) { throw new RuntimeException(); }
}
