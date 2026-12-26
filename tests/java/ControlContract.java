import java.io.EOFException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;

/** Exercises the exact Java classes bundled in ControlSession.dex on a desktop JVM. */
public class ControlContract implements TouchPlayer.Sink {
    private final List<String> transitions = new ArrayList<>();
    private long time = 10000, stopAt = Long.MAX_VALUE, down;
    private boolean rejectMovement;

    public long now() { return time; }

    public boolean await(long deadline) {
        assert deadline >= time;
        time = deadline;
        return time < stopAt;
    }

    public boolean send(long downTime, int action, int count, int[] ids, int[] xs, int[] ys) {
        if (action == 0) down = time;
        assert down == downTime && time >= downTime;
        if (action == 2) return !rejectMovement;
        StringBuilder event = new StringBuilder((time - 10000) + ":" + action + ":");
        for (int i = 0; i < count; i++) event.append(ids[i]);
        transitions.add(event.toString());
        return true;
    }

    private static byte[] packet(String text) {
        return Base64.getDecoder().decode(text);
    }

    public static void main(String[] args) throws Exception {
        ControlContract sink = new ControlContract();
        assert TouchPlayer.play(packet(args[0]), sink);
        assert sink.transitions.equals(Arrays.asList("0:0:0", "55:1:0", "145:0:1", "200:1:1"));
        sink = new ControlContract();
        assert TouchPlayer.play(packet(args[1]), sink);
        assert sink.transitions.equals(Arrays.asList("0:0:0", "0:261:01", "320:6:01", "320:1:1"));
        sink = new ControlContract();
        assert TouchPlayer.play(packet(args[2]), sink);
        assert sink.transitions.equals(Arrays.asList(
                "0:0:0", "30:261:01", "80:6:01", "85:261:12", "120:262:12", "135:1:1"));
        sink = new ControlContract();
        assert TouchPlayer.play(packet(args[3]), sink);
        assert sink.transitions.equals(Arrays.asList("0:0:0", "850:1:0"));

        sink = new ControlContract();
        sink.stopAt = 10064;
        assert !TouchPlayer.play(packet(args[1]), sink);
        assert sink.transitions.equals(Arrays.asList("0:0:0", "0:261:01", "64:3:01"));
        sink = new ControlContract();
        sink.rejectMovement = true;
        assert !TouchPlayer.play(packet(args[1]), sink);
        assert sink.transitions.equals(Arrays.asList("0:0:0", "0:261:01", "16:3:01"));
        sink = new ControlContract();
        try {
            TouchPlayer.play(Arrays.copyOf(packet(args[3]), 13), sink);
            throw new AssertionError("truncated input accepted");
        } catch (EOFException expected) {
            assert sink.transitions.equals(Arrays.asList("0:0:0", "0:3:0"));
        }
        assert !TouchPlayer.play(new byte[] {0, 0, 0, 1, 1}, new ControlContract());

        int[] initial = {0, 0, 0, 0};
        int[] minor = {29, 0, 0, 0};
        int[] shifted = {30, 0, 0, 0};
        int[] changed = {30, 30 << 8, 30 << 16, 0};
        FrameChange tracker = new FrameChange(false, 50, 500);
        assert !tracker.sample(initial, 10);
        assert !tracker.sample(minor, 50) && tracker.percent == 0;
        assert !tracker.sample(shifted, 100) && tracker.percent == 25;
        assert tracker.sample(changed, 150) && tracker.percent == 75;
        tracker = new FrameChange(true, 25, 500);
        assert !tracker.sample(initial, 100);
        assert !tracker.sample(minor, 400);
        assert !tracker.sample(shifted, 600);
        assert !tracker.sample(shifted, 1099);
        assert tracker.sample(shifted, 1100) && tracker.percent == 0;
        System.out.println("OK");
    }
}
