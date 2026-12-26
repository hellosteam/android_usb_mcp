/** Count pixels whose RGB channels differ visibly from the reference frame. */
final class FrameChange {
    private int[] reference;
    private long since;
    private final int threshold;
    private final long settleMs;
    final boolean stable;
    int percent;

    FrameChange(boolean stable, int threshold, int settleMs) {
        this.stable = stable;
        this.threshold = threshold;
        this.settleMs = settleMs;
    }

    boolean sample(int[] current, long time) {
        if (reference == null) {
            reference = current;
            since = time;
            return false;
        }
        int different = 0;
        for (int i = 0; i < current.length; i++) {
            int a = current[i], b = reference[i];
            if (Math.abs((a & 255) - (b & 255)) >= 30
                    || Math.abs(((a >> 8) & 255) - ((b >> 8) & 255)) >= 30
                    || Math.abs(((a >> 16) & 255) - ((b >> 16) & 255)) >= 30) {
                different++;
            }
        }
        percent = different * 100 / current.length;
        if (!stable) {
            return percent >= threshold;
        }
        if (percent >= threshold) {
            reference = current;
            since = time;
        }
        return time - since >= settleMs;
    }
}
