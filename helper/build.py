"""Rebuild the small, bundled Android helper from source (optional)."""

import os
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def build() -> None:
    sdk = Path(os.environ["ANDROID_HOME"])
    jdk = Path(os.environ["JAVA_HOME"])
    api = sdk / "platforms/android-35/android.jar"
    d8 = sdk / "build-tools/34.0.0/lib/d8.jar"
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(
            [
                jdk / "bin/javac",
                "-encoding",
                "UTF-8",
                "-source",
                "8",
                "-target",
                "8",
                "-bootclasspath",
                api,
                "-d",
                out,
                *sorted(HERE.glob("*.java")),
            ],
            check=True,
        )
        for name in ("AndroidBridge", "ControlSession"):
            dest = Path(out) / name
            dest.mkdir()
            files = (
                sorted(Path(out).glob("*.class"))
                if name == "ControlSession"
                else sorted(Path(out).glob("AndroidBridge*.class"))
            )
            subprocess.run(
                [
                    jdk / "bin/java",
                    "-cp",
                    d8,
                    "com.android.tools.r8.D8",
                    "--min-api",
                    "24",
                    "--lib",
                    api,
                    "--output",
                    dest,
                    *files,
                ],
                check=True,
            )
            (HERE / f"{name}.dex").write_bytes((dest / "classes.dex").read_bytes())


if __name__ == "__main__":
    build()
