import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.IOException;

/** Device-clock playback. Kept independent of Android for JVM contract tests. */
final class TouchPlayer {
    interface Sink {
        long now();
        boolean await(long deadline);
        boolean send(long downTime, int action, int count, int[] ids, int[] xs, int[] ys);
    }

    static boolean play(byte[] packet, Sink sink) throws IOException {
        DataInputStream in = new DataInputStream(new ByteArrayInputStream(packet));
        int[] ids = new int[5], xs = new int[5], ys = new int[5];
        long start = sink.now();
        long downTime = 0;
        int active = 0;
        int previous = -1;
        try {
            while (in.available() > 0) {
                int time = in.readUnsignedShort();
                int action = in.readUnsignedShort();
                int count = in.readUnsignedByte();
                int type = action & 255, index = action >> 8;
                if (time < previous || time > 5000 || count > 5 || index >= count) {
                    return false;
                }
                if (!((type == 0 && active == 0 && count == 1)
                        || (type == 1 && active == 1 && count == 1)
                        || (type == 2 && count == active)
                        || (type == 5 && active > 0 && count == active + 1 && index == active)
                        || (type == 6 && active > 1 && count == active))) {
                    return false;
                }
                if (!sink.await(start + time)) {
                    return false;
                }
                previous = time;
                for (int i = 0; i < count; i++) {
                    int id = in.readUnsignedByte();
                    if (id >= 5 || (i < active && ids[i] != id)) {
                        return false;
                    }
                    ids[i] = id;
                    xs[i] = in.readUnsignedShort();
                    ys[i] = in.readUnsignedShort();
                }
                if (type == 0) {
                    downTime = sink.now();
                }
                if (!sink.send(downTime, action, count, ids, xs, ys)) {
                    return false;
                }
                active = count;
                if (type == 1 || type == 6) {
                    active--;
                    for (int i = index; i < active; i++) {
                        ids[i] = ids[i + 1];
                        xs[i] = xs[i + 1];
                        ys[i] = ys[i + 1];
                    }
                }
            }
            return previous >= 0 && active == 0;
        } finally {
            if (active != 0) {
                sink.send(downTime, 3 /* ACTION_CANCEL */, active, ids, xs, ys);
            }
        }
    }
}
