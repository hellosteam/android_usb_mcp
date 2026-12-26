import base64
import io
import math
import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

import gestures
from adb import AndroidError
from runtime import ROOT
from screen import Size

SIZE = Size(width=1000, height=2000)
STEPS = TypeAdapter(gestures.Steps)
DOUBLE = {"type": "tap", "x": 10, "y": 20, "count": 2}
PINCH = {
    "type": "pinch",
    "x": 500,
    "y": 1000,
    "start_radius": 150,
    "end_radius": 300,
    "rotate_degrees": 180,
    "duration_ms": 320,
}
DRAG = {
    "type": "drag",
    "x1": 50,
    "y1": 80,
    "x2": 250,
    "y2": 100,
    "duration_ms": 200,
    "hold_ms": 650,
}
STAGGERED = {
    "type": "touch",
    "fingers": [
        [{"x": 10, "y": 10, "t_ms": 0}, {"x": 90, "y": 50, "t_ms": 80}],
        [{"x": 5, "y": 90, "t_ms": 30}, {"x": 5, "y": 90, "t_ms": 135}],
        [{"x": 20, "y": 10, "t_ms": 85}, {"x": 70, "y": 100, "t_ms": 120}],
    ],
}


def compile_step(step):
    return gestures.compile_steps(STEPS.validate_python([step]), SIZE, None)[0]


def frames(step):
    stream = io.BytesIO(base64.b64decode(compile_step(step).payload))
    events = []
    while header := stream.read(5):
        time, action, count = struct.unpack(">HHB", header)
        pointers = [struct.unpack(">BHH", stream.read(5)) for _ in range(count)]
        events.append((time, action, pointers))
    return events


def test_double_tap_and_hold_drag_timing():
    assert [(t, a) for t, a, _ in frames(DOUBLE)] == [
        (0, 0),
        (55, 1),
        (145, 0),
        (200, 1),
    ]
    drag = frames(DRAG)
    assert drag[0] == (0, 0, [(0, 50, 80)])
    assert 650 < drag[1][0] <= 666
    assert drag[-2:] == [(850, 2, [(0, 250, 100)]), (850, 1, [(0, 250, 100)])]


def test_rotation_interpolates_a_curve():
    events = frames(PINCH)
    assert events[1] == (0, 261, [(0, 350, 1000), (1, 650, 1000)])
    assert (160, 2, [(0, 500, 775), (1, 500, 1225)]) in events
    assert events[-1] == (320, 1, [(1, 200, 1000)])
    for t, _, points in events:
        for _, x, y in points:
            assert abs(math.hypot(x - 500, y - 1000) - (150 + 150 * t / 320)) < 1


def test_pointer_ids_survive_index_change():
    events = frames(STAGGERED)
    transitions = [(t, a, [i for i, _, _ in pts]) for t, a, pts in events if a != 2]
    assert transitions == [
        (0, 0, [0]),
        (30, 261, [0, 1]),
        (80, 6, [0, 1]),
        (85, 261, [1, 2]),
        (120, 262, [1, 2]),
        (135, 1, [1]),
    ]


def test_five_concurrent_fingers_and_explicit_waypoints():
    paths = [
        [{"x": x, "y": y, "t_ms": t} for y, t in ((1, 0), (55, 41), (0, 68))]
        for x in range(5)
    ]
    events = frames({"type": "touch", "fingers": paths})
    assert (41, 2, [(i, i, 55) for i in range(5)]) in events
    assert [a for _, a, _ in events[:5]] == [0, 261, 517, 773, 1029]
    assert events[-1] == (68, 1, [(4, 4, 0)])
    with pytest.raises(ValidationError):
        compile_step({"type": "touch", "fingers": paths * 2})


@pytest.mark.parametrize(
    "step",
    [
        {**DOUBLE, "count": 0},
        {**DOUBLE, "x": True},
        {**DOUBLE, "unexpected": "shell"},
        {"type": "touch", "fingers": [[]]},
        {"type": "key", "key": "REBOOT"},
        {"type": "text", "mode": "keys", "text": "test"},
        {"type": "tap", "x": 50.1, "y": 42},
        {**PINCH, "angle_degrees": float("nan")},
    ],
)
def test_strict_schema_rejects_invalid_payload(step):
    with pytest.raises(ValidationError):
        compile_step(step)


@pytest.mark.parametrize(
    "step",
    [
        {**DRAG, "hold_ms": 4900},
        {**DOUBLE, "duration_ms": 3000},
        {**PINCH, "x": 100},
        {**PINCH, "y": 40},
        {**DRAG, "x2": 1000},
        {"type": "touch", "fingers": [[{"x": 0, "y": 0, "t_ms": t} for t in (0, 0)]]},
        {"type": "touch", "fingers": [[{"x": 0, "y": 0, "t_ms": t} for t in (10, 20)]]},
    ],
)
def test_path_validation_before_injection(step):
    with pytest.raises(AndroidError):
        compile_step(step)


def test_sequence_time_and_length_limits():
    for items in ([], [DOUBLE] * 25):
        with pytest.raises(ValidationError):
            STEPS.validate_python(items)
    pauses = STEPS.validate_python([{"type": "pause", "duration_ms": 5000}] * 4)
    assert len(gestures.compile_steps(pauses[:3], SIZE, None)) == 3
    with pytest.raises(AndroidError, match="15"):
        gestures.compile_steps(pauses, SIZE, None)


def test_jvm_plays_python_packets_and_compares_frames(tmp_path):
    home = os.environ.get("JAVA_HOME")
    path = str(Path(home) / "bin") if home else None
    java = shutil.which("java", path=path)
    javac = shutil.which("javac", path=path)
    if not java or not javac:
        pytest.skip("JDK not available to exercise the Java device logic")
    subprocess.run(
        [
            javac,
            "-encoding",
            "UTF-8",
            "-d",
            tmp_path,
            ROOT / "helper/TouchPlayer.java",
            ROOT / "helper/FrameChange.java",
            ROOT / "tests/java/ControlContract.java",
        ],
        check=True,
        timeout=20,
        capture_output=True,
    )
    payloads = [compile_step(cmd).payload for cmd in (DOUBLE, PINCH, STAGGERED, DRAG)]
    run = subprocess.run(
        [java, "-ea", "-cp", tmp_path, "ControlContract", *payloads],
        check=False,
        capture_output=True,
        timeout=10,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == b"OK"
