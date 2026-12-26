import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.UiAutomation;
import android.graphics.Bitmap;
import android.graphics.Point;
import android.graphics.Rect;
import android.os.Build;
import android.os.SystemClock;
import android.util.Base64;
import android.util.Xml;
import android.view.Display;
import android.view.InputDevice;
import android.view.KeyCharacterMap;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.xmlpull.v1.XmlSerializer;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.GZIPOutputStream;

/** A foreground-only command loop over ADB stdio. No network listener or APK. */
public final class ControlSession implements TouchPlayer.Sink {
    private final UiAutomation automation;
    private final ArrayBlockingQueue<String> queue = new ArrayBlockingQueue<>(2);
    private final MotionEvent.PointerProperties[] properties = new MotionEvent.PointerProperties[5];
    private final MotionEvent.PointerCoords[] coords = new MotionEvent.PointerCoords[5];
    private final AtomicBoolean stopped = new AtomicBoolean();
    private Display display;
    private Object windowManager;
    private Method isKeyguardLocked;
    private int nodeCount;

    private ControlSession(UiAutomation automation) {
        this.automation = automation;
        for (int i = 0; i < 5; ++i) {
            properties[i] = new MotionEvent.PointerProperties();
            properties[i].toolType = MotionEvent.TOOL_TYPE_FINGER;
            coords[i] = new MotionEvent.PointerCoords();
            coords[i].size = 1;
        }
        try {
            Class<?> dm = Class.forName("android.hardware.display.DisplayManagerGlobal");
            Object instance = dm.getMethod("getInstance").invoke(null);
            display = (Display) dm.getMethod("getRealDisplay", int.class).invoke(instance, 0);
        } catch (Exception ignored) {
            // Fall back to the current screenshot dimensions on this ROM.
        }
        try {
            windowManager = Class.forName("android.view.WindowManagerGlobal")
                    .getMethod("getWindowManagerService").invoke(null);
            isKeyguardLocked = Class.forName("android.view.IWindowManager")
                    .getMethod("isKeyguardLocked");
        } catch (Exception ignored) {
            // The host treats unavailable lock information as unknown.
        }
        AccessibilityServiceInfo info = automation.getServiceInfo();
        if (info != null) {
            info.flags |= AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS;
            automation.setServiceInfo(info);
        }
    }

    public long now() {
        return SystemClock.uptimeMillis();
    }

    public boolean await(long deadline) {
        while (!stopped.get()) {
            long remaining = deadline - now();
            if (remaining <= 0) return true;
            SystemClock.sleep(Math.min(remaining, 12));
        }
        return false;
    }

    public boolean send(long downTime, int action, int count, int[] ids, int[] xs, int[] ys) {
        int type = action & 255;
        for (int i = 0; i < count; i++) {
            properties[i].id = ids[i];
            coords[i].x = xs[i];
            coords[i].y = ys[i];
            boolean lifted = type == MotionEvent.ACTION_UP || type == MotionEvent.ACTION_CANCEL
                    || (type == MotionEvent.ACTION_POINTER_UP && i == (action >> 8));
            coords[i].pressure = lifted ? 0 : 1;
        }
        MotionEvent event = MotionEvent.obtain(downTime, now(), action, count, properties, coords,
                0, 0, 1, 1, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
        try {
            return automation.injectInputEvent(event, type != MotionEvent.ACTION_MOVE);
        } finally {
            event.recycle();
        }
    }

    private boolean key(String name) {
        int code = KeyEvent.keyCodeFromString("KEYCODE_" + name);
        if (code == KeyEvent.KEYCODE_UNKNOWN) return false;
        long down = now();
        if (!automation.injectInputEvent(new KeyEvent(down, down, KeyEvent.ACTION_DOWN, code, 0), true)) {
            return false;
        }
        await(down + 60);
        return automation.injectInputEvent(new KeyEvent(down, now(), KeyEvent.ACTION_UP, code, 0), true);
    }

    private boolean typeKeys(String text) {
        KeyCharacterMap map = KeyCharacterMap.load(KeyCharacterMap.VIRTUAL_KEYBOARD);
        KeyEvent[] events = map.getEvents(text.toCharArray());
        if (events == null) return false;
        // If interrupted mid-key, release any keys still held, including Shift.
        java.util.HashSet<Integer> held = new java.util.HashSet<>();
        try {
            for (KeyEvent e : events) {
                if (stopped.get()) return false;
                if (!automation.injectInputEvent(KeyEvent.changeTimeRepeat(e, now(), 0), true)) {
                    return false;
                }
                if (e.getAction() == KeyEvent.ACTION_DOWN) held.add(e.getKeyCode());
                if (e.getAction() == KeyEvent.ACTION_UP) held.remove(e.getKeyCode());
            }
            return true;
        } finally {
            for (int code : held) {
                automation.injectInputEvent(new KeyEvent(KeyEvent.ACTION_UP, code), false);
            }
        }
    }

    private Point screenSize() {
        Point size = new Point();
        if (display != null) display.getRealSize(size);
        if (size.x <= 0 || size.y <= 0) {
            Bitmap screen = automation.takeScreenshot();
            if (screen == null) throw new IllegalStateException();
            size.set(screen.getWidth(), screen.getHeight());
            screen.recycle();
        }
        return size;
    }

    private int locked() {
        try {
            if (isKeyguardLocked != null) {
                return (Boolean) isKeyguardLocked.invoke(windowManager) ? 1 : 0;
            }
        } catch (Exception ignored) {
            // Some versions only expose this to system services.
        }
        return -1;
    }

    private void state() {
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        Point size = screenSize();
        String pkg = root == null || root.getPackageName() == null ? "-" : root.getPackageName().toString();
        String meta = size.x + " " + size.y + " " + locked() + " " + pkg;
        reply("OK", meta.getBytes(StandardCharsets.UTF_8));
    }

    private static void reply(String status, byte[] data) {
        System.out.println("ARM " + status + (data == null ? "" : " " + Base64.encodeToString(data, Base64.NO_WRAP)));
        System.out.flush();
    }

    private void previewReply(byte[] data, String edge) {
        if (Integer.parseInt(edge) > 480) {
            reply("OK", data);
            return;
        }
        // Preserve the line protocol but pace small previews on unreliable USB links.
        byte[] encoded = Base64.encode(data, Base64.NO_WRAP);
        System.out.print("ARM OK ");
        for (int i = 0; i < encoded.length && !stopped.get(); i += 1024) {
            System.out.write(encoded, i, Math.min(1024, encoded.length - i));
            System.out.flush();
            SystemClock.sleep(5);
        }
        System.out.println();
        System.out.flush();
    }

    private void input(String[] args) throws Exception {
        // input <package> <width> <height> <kind> <payload>
        if (args.length != 6) {
            reply("INVALID", null);
            return;
        }
        // Standalone system keys, including WAKEUP, need no foreground window.
        if ("-".equals(args[1]) && "key".equals(args[4])) {
            reply(!stopped.get() && key(args[5]) ? "OK" : "REFUSED", null);
            return;
        }
        if (locked() == 1) {
            reply("LOCKED", null);
            return;
        }
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null || !args[1].contentEquals(String.valueOf(root.getPackageName()))) {
            reply("APP_CHANGED", null);
            return;
        }
        Point size = screenSize();
        if (size.x != Integer.parseInt(args[2]) || size.y != Integer.parseInt(args[3])) {
            reply("RESIZED", null);
            return;
        }
        if (stopped.get()) return;
        String kind = args[4];
        String result;
        if ("touch".equals(kind)) {
            result = TouchPlayer.play(Base64.decode(args[5], Base64.DEFAULT), this) ? "OK" : "REFUSED";
        } else if ("key".equals(kind)) {
            result = key(args[5]) ? "OK" : "REFUSED";
        } else if ("keys".equals(kind)) {
            String text = new String(Base64.decode(args[5], Base64.DEFAULT), StandardCharsets.US_ASCII);
            result = typeKeys(text) ? "OK" : "REFUSED";
        } else if ("insert".equals(kind) || "replace".equals(kind)) {
            String text = "-".equals(args[5]) ? "" : new String(
                    Base64.decode(args[5], Base64.DEFAULT), StandardCharsets.UTF_8);
            result = AndroidBridge.edit(automation, kind, text, args[1], stopped);
        } else {
            result = "INVALID";
        }
        reply(result, null);
    }

    private static String text(CharSequence value) {
        return value == null ? "" : value.toString().replaceAll("[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f]", "");
    }

    private void node(XmlSerializer xml, AccessibilityNodeInfo n, int depth) throws Exception {
        if (stopped.get() || ++nodeCount > 3000 || depth > 80) throw new IllegalStateException();
        Rect r = new Rect();
        n.getBoundsInScreen(r);
        xml.startTag(null, "node");
        xml.attribute(null, "package", text(n.getPackageName()));
        xml.attribute(null, "class", text(n.getClassName()));
        xml.attribute(null, "resource-id", text(n.getViewIdResourceName()));
        xml.attribute(null, "bounds", r.toShortString());
        if (n.isPassword()) {
            xml.attribute(null, "password", "true");
        } else {
            xml.attribute(null, "text", text(n.getText()));
            xml.attribute(null, "content-desc", text(n.getContentDescription()));
        }
        if (n.isClickable()) xml.attribute(null, "clickable", "true");
        if (n.isLongClickable()) xml.attribute(null, "long-clickable", "true");
        if (n.isScrollable()) xml.attribute(null, "scrollable", "true");
        if (n.isCheckable()) xml.attribute(null, "checkable", "true");
        if (n.isChecked()) xml.attribute(null, "checked", "true");
        if (n.isSelected()) xml.attribute(null, "selected", "true");
        if (n.isFocused()) xml.attribute(null, "focused", "true");
        if (n.isEditable()) xml.attribute(null, "editable", "true");
        if (!n.isEnabled()) xml.attribute(null, "enabled", "false");
        for (int i = 0; i < n.getChildCount(); ++i) {
            AccessibilityNodeInfo child = n.getChild(i);
            if (child != null && child.isVisibleToUser()) node(xml, child, depth + 1);
        }
        xml.endTag(null, "node");
    }

    private void hierarchy() throws Exception {
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null) {
            reply("NO_UI", null);
            return;
        }
        nodeCount = 0;
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (GZIPOutputStream gzip = new GZIPOutputStream(out)) {
            XmlSerializer xml = Xml.newSerializer();
            xml.setOutput(gzip, "UTF-8");
            xml.startTag(null, "hierarchy");
            xml.attribute(null, "rotation", String.valueOf(display == null ? -1 : display.getRotation()));
            node(xml, root, 0);
            xml.endTag(null, "hierarchy");
            xml.flush();
        }
        reply("OK", out.toByteArray());
    }

    private void frames(String[] args) throws Exception {
        // frames <count> <interval ms> <edge> [x y w h]. Sample against the
        // phone's clock before transferring any images across the USB link.
        int count = Integer.parseInt(args[1]), interval = Integer.parseInt(args[2]);
        int edge = Integer.parseInt(args[3]);
        if (count < 2 || count > 6 || interval < 100 || interval > 2000
                || (count - 1) * interval > 6000 || edge < 160 || edge > 720) {
            reply("INVALID", null);
            return;
        }
        String[] preview = Arrays.copyOfRange(args, 2, args.length);
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        DataOutputStream frames = new DataOutputStream(bytes);
        long start = now();
        for (int i = 0; i < count; i++) {
            if (!await(start + i * interval)) return;
            Bitmap bitmap = automation.takeScreenshot();
            if (bitmap == null) {
                reply("CAPTURE_FAILED", null);
                return;
            }
            try {
                frames.writeInt((int) (now() - start));
                byte[] data = AndroidBridge.encode(bitmap, preview);
                frames.writeInt(data.length);
                frames.write(data);
            } finally {
                bitmap.recycle();
            }
        }
        frames.flush();
        previewReply(bytes.toByteArray(), preview[1]);
    }

    private void watch(String[] args) throws Exception {
        // watch <stable|changed> <percent> <quiet ms> <timeout ms> <edge> [x y w h]
        FrameChange tracker = new FrameChange("stable".equals(args[1]),
                Integer.parseInt(args[2]), Integer.parseInt(args[3]));
        long start = now(), end = start + Integer.parseInt(args[4]);
        String[] preview = Arrays.copyOfRange(args, 4, args.length);
        int samples = 0;
        while (!stopped.get()) {
            Bitmap frame = automation.takeScreenshot();
            if (frame == null) {
                reply("CAPTURE_FAILED", null);
                return;
            }
            try {
                Bitmap crop = AndroidBridge.region(frame, preview);
                Bitmap tiny = Bitmap.createScaledBitmap(crop, 64, 64, true);
                Bitmap readable = Build.VERSION.SDK_INT >= 26 && tiny.getConfig() == Bitmap.Config.HARDWARE
                        ? tiny.copy(Bitmap.Config.ARGB_8888, false) : tiny;
                int[] pixels = new int[4096];
                readable.getPixels(pixels, 0, 64, 0, 0, 64, 64);
                if (readable != tiny) readable.recycle();
                if (tiny != crop) tiny.recycle();
                if (crop != frame) crop.recycle();
                boolean matched = tracker.sample(pixels, now());
                ++samples;
                if (matched || now() >= end) {
                    String meta = "WAIT " + (matched ? 1 : 0) + " " + (now()-start) + " "
                            + samples + " " + tracker.percent + "\n";
                    ByteArrayOutputStream out = new ByteArrayOutputStream();
                    out.write(meta.getBytes(StandardCharsets.US_ASCII));
                    out.write(AndroidBridge.encode(frame, preview));
                    previewReply(out.toByteArray(), preview[1]);
                    return;
                }
            } finally {
                frame.recycle();
            }
            await(Math.min(now() + 150, end));
        }
    }

    private void readCommands() {
        try {
            BufferedReader reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
            String line;
            while ((line = reader.readLine()) != null && !"close".equals(line)) {
                if (line.length() > 65536 || !queue.offer(line)) break;
            }
        } catch (Exception ignored) {
            // End of ADB transport. The worker cancels any active pointers.
        } finally {
            stopped.set(true);
            queue.offer("close");
        }
    }

    private void loop() throws Exception {
        Thread reader = new Thread(new Runnable() {
            public void run() { readCommands(); }
        }, "AndroidUsbInput");
        reader.setDaemon(true);
        reader.start();
        reply("READY", null);
        while (!stopped.get()) {
            // An idle live client sends ping. This watchdog also cleans up if
            // the host is suspended or disappears without closing the pipe.
            String line = queue.poll(90, TimeUnit.SECONDS);
            if (line == null || stopped.get() || "close".equals(line)) break;
            String[] args = line.split(" ");
            try {
                switch (args[0]) {
                    case "ping": reply("OK", "PONG".getBytes(StandardCharsets.US_ASCII)); break;
                    case "state": state(); break;
                    case "png":
                    case "preview":
                        Bitmap frame = automation.takeScreenshot();
                        if (frame == null) {
                            reply("CAPTURE_FAILED", null);
                        } else {
                            try {
                                previewReply(AndroidBridge.encode(frame, args), args[1]);
                            } finally {
                                frame.recycle();
                            }
                        }
                        break;
                    case "ui": hierarchy(); break;
                    case "frames": frames(args); break;
                    case "watch": watch(args); break;
                    case "input": input(args); break;
                    default: reply("INVALID", null);
                }
            } catch (AndroidBridge.InvalidRegion invalid) {
                reply("INVALID_REGION", null);
            } catch (SecurityException denied) {
                reply("DENIED", null);
            } catch (Exception failed) {
                reply("FAILED", null);
            }
        }
    }

    public static void main(String[] args) {
        UiAutomation ui = null;
        try {
            ui = AndroidBridge.connect();
            new ControlSession(ui).loop();
        } catch (Exception | LinkageError ignored) {
            reply("UNAVAILABLE", null);
        } finally {
            AndroidBridge.disconnect(ui);
        }
        System.exit(0);
    }
}
