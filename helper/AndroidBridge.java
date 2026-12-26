import android.app.UiAutomation;
import android.graphics.Bitmap;
import android.os.Build;
import android.os.Bundle;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Base64;
import android.view.accessibility.AccessibilityNodeInfo;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;

/** One-shot shell helper. No APK, clipboard, network access or persistent service. */
public final class AndroidBridge {
    static final class InvalidRegion extends IllegalArgumentException {}

    static Bitmap region(Bitmap screen, String[] args) {
        if (args.length == 6) {
            int x = Integer.parseInt(args[2]), y = Integer.parseInt(args[3]);
            int width = Integer.parseInt(args[4]), height = Integer.parseInt(args[5]);
            if (x < 0 || y < 0 || width <= 0 || height <= 0
                    || screen.getWidth() - x < width || screen.getHeight() - y < height) {
                throw new InvalidRegion();
            }
            return Bitmap.createBitmap(screen, x, y, width, height);
        }
        return screen;
    }

    static byte[] encode(Bitmap screen, String[] args) {
        int limit = Integer.parseInt(args[1]);
        String header = "SCREEN_SIZE:" + screen.getWidth() + "x" + screen.getHeight() + "\n";
        Bitmap crop = region(screen, args);
        int w = crop.getWidth();
        int h = crop.getHeight();
        float scale = Math.min(1f, (float) limit / Math.max(w, h));
        Bitmap small = Bitmap.createScaledBitmap(crop, Math.max(1, Math.round(w * scale)),
                Math.max(1, Math.round(h * scale)), true);
        ByteArrayOutputStream encoded = new ByteArrayOutputStream();
        byte[] prefix = header.getBytes(StandardCharsets.US_ASCII);
        encoded.write(prefix, 0, prefix.length);
        try {
            Bitmap.CompressFormat format = "png".equals(args[0])
                    ? Bitmap.CompressFormat.PNG : Bitmap.CompressFormat.JPEG;
            if (!small.compress(format, limit <= 480 ? 65 : 87, encoded)) {
                throw new IllegalStateException("CAPTURE_FAILED");
            }
            return encoded.toByteArray();
        } finally {
            if (small != crop) small.recycle();
            if (crop != screen) crop.recycle();
        }
    }

    private static boolean preview(UiAutomation automation, String[] args) {
        Bitmap screen = automation.takeScreenshot();
        if (screen == null) {
            return false;
        }
        byte[] data = encode(screen, args);
        for (int offset = 0; offset < data.length; offset += 1024) {
            System.out.write(data, offset, Math.min(1024, data.length - offset));
            System.out.flush();
            if (Integer.parseInt(args[1]) <= 720) {
                // Small previews are intended for unreliable USB connections.
                SystemClock.sleep(6);
            }
        }
        return true;
    }

    private static AccessibilityNodeInfo focusedEditor(UiAutomation automation, AtomicBoolean stop) {
        // Some ROMs report input focus before the active window is ready.
        for (int attempt = 0; attempt < 10; ++attempt) {
            if (stop != null && stop.get()) return null;
            AccessibilityNodeInfo node = automation.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            if (node != null && node.isEnabled() && node.isEditable()) {
                return node;
            }
            AccessibilityNodeInfo root = automation.getRootInActiveWindow();
            if (root != null) {
                node = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
                if (node != null && node.isEnabled() && node.isEditable()) {
                    return node;
                }
            }
            SystemClock.sleep(100);
        }
        return null;
    }

    static String edit(UiAutomation automation, String mode, String text,
                       String expectedPackage, AtomicBoolean stop) {
        AccessibilityNodeInfo node = focusedEditor(automation, stop);
        if (node == null) {
            return "NO_FOCUS";
        }
        if (node.isPassword()) {
            return "PASSWORD";
        }
        if (expectedPackage != null && !expectedPackage.equals(String.valueOf(node.getPackageName()))) {
            return "APP_CHANGED";
        }
        if (mode.equals("insert")) {
            CharSequence old = node.getText();
            int start = node.getTextSelectionStart();
            int end = node.getTextSelectionEnd();
            if (Build.VERSION.SDK_INT >= 26 && node.isShowingHintText()) {
                old = null;
            }
            if (old != null && old.length() != 0) {
                if (start < 0 || end < 0 || Math.max(start, end) > old.length()) {
                    return "SELECTION";
                }
                text = old.subSequence(0, Math.min(start, end)).toString() + text
                        + old.subSequence(Math.max(start, end), old.length());
            }
        } else if (!mode.equals("replace")) {
            return "MODE";
        }
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        if (stop != null && stop.get()) return "REFUSED";
        return node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args) ? "OK" : "REFUSED";
    }

    static UiAutomation connect() throws Exception {
        // ART has already mapped this DEX. Unlink it before any USB transfers.
        String dex = System.getenv("CLASSPATH");
        if (dex != null && dex.matches("/data/local/tmp/android-usb-[0-9a-f]{16}\\.dex")) {
            new File(dex).delete();
        }
        if (Looper.getMainLooper() == null) {
            Looper.prepareMainLooper();
        }
        HandlerThread handler = new HandlerThread("AndroidBridge");
        handler.start();
        // app_process runs with the same automation connection as uiautomator.
        Object connection = Class.forName("android.app.UiAutomationConnection").getConstructor().newInstance();
        UiAutomation automation = UiAutomation.class.getConstructor(
                Looper.class, Class.forName("android.app.IUiAutomationConnection")
        ).newInstance(handler.getLooper(), connection);
        UiAutomation.class.getMethod("connect", int.class).invoke(
                automation, UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES);
        return automation;
    }

    static void disconnect(UiAutomation automation) {
        if (automation != null) {
            try {
                UiAutomation.class.getMethod("disconnect").invoke(automation);
            } catch (Exception ignored) {
                // The shell process is about to exit.
            }
        }
    }

    public static void main(String[] args) {
        String result = "UNAVAILABLE";
        UiAutomation automation = null;
        try {
            automation = connect();
            if (args[0].equals("preview")) {
                if (preview(automation, args)) {
                    result = null;
                }
            } else {
                String line = new BufferedReader(new InputStreamReader(
                        System.in, StandardCharsets.US_ASCII)).readLine();
                String text = new String(Base64.decode(line, Base64.DEFAULT), StandardCharsets.UTF_8);
                result = edit(automation, args[0], text, null, null);
            }
        } catch (InvalidRegion invalid) {
            result = "INVALID_REGION";
        } catch (Exception | LinkageError ignored) {
            // Never print field contents, arguments or hidden API exceptions.
        } finally {
            disconnect(automation);
        }
        if (result != null) {
            System.out.println("FOCUSED_TEXT:" + result);
        }
        System.exit(0);
    }
}
