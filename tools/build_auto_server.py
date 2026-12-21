"""Build optional scrcpy variants. Arguments: upstream git repo, Android platform, build tools."""
from pathlib import Path
import io
import os
import subprocess as sp
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
COMMITS = {"3.1": "0e2d084751b0513f5db1b7e7afc5460766f4b5c7",
           "5.1": "3d624f8bab1295f3e8afc104296024128f62189a"}
PACKAGE = "com/genymobile/scrcpy"


def replace(path, old, new):
    text = path.read_text(encoding="utf8")
    assert text.count(old) == 1
    path.write_text("// Modified by ScrcpyGate: runtime encoder controls.\n" +
                    text.replace(old, new), encoding="utf8")


def build(version, repo, platform, tools, tmp):
    archive = sp.check_output(["git", "-C", repo, "archive", "--format=zip", COMMITS[version],
                               "server/src/main", "LICENSE"])
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        z.extractall(tmp)
    src = tmp / "server/src/main"
    java = src / "java"
    pkg = java / PACKAGE
    reader = pkg / "control/ControlMessageReader.java"
    replace(reader, "        int type = dis.readUnsignedByte();", """        int type = dis.readUnsignedByte();
        while (type == 125) {
            int rate = dis.readInt();
            if (rate >= 100000 && rate <= 10000000) {
                com.genymobile.scrcpy.video.SurfaceEncoder.requestedRate = rate;
            }
            type = dis.readUnsignedByte();
        }""")
    replace(pkg / "video/SurfaceEncoder.java", "    private final int videoBitRate;",
            "    public static volatile int requestedRate;\n    private final int videoBitRate;")
    replace(pkg / "video/SurfaceEncoder.java", "        MediaCodec.BufferInfo bufferInfo = new MediaCodec.BufferInfo();",
            """        int applied = videoBitRate;
        MediaCodec.BufferInfo bufferInfo = new MediaCodec.BufferInfo();""")
    replace(pkg / "video/SurfaceEncoder.java", "            int outputBufferId = codec.dequeueOutputBuffer(bufferInfo, -1);",
            """            int rate = requestedRate;
            if (rate > 0 && rate <= videoBitRate && rate != applied) {
                android.os.Bundle params = new android.os.Bundle();
                params.putInt(MediaCodec.PARAMETER_KEY_VIDEO_BITRATE, rate);
                try {
                    codec.setParameters(params);
                    applied = rate;
                    Ln.i("SG_RATE " + rate);
                } catch (RuntimeException e) {
                    if (requestedRate == rate) requestedRate = 0;
                    Ln.w("SG_RATE unsupported");
                }
            }
            int outputBufferId = codec.dequeueOutputBuffer(bufferInfo, -1);""")
    if version == "5.1":
        # Private byte 126 carries no payload. Coalesce requests and keep all
        # setParameters calls on the thread that owns the running codec.
        replace(reader, "        while (type == 125) {", """        while (type == 125 || type == 126) {
            if (type == 126) {
                com.genymobile.scrcpy.video.SurfaceEncoder.requestSync.set(true);
                type = dis.readUnsignedByte();
                continue;
            }""")
        encoder = pkg / "video/SurfaceEncoder.java"
        # This thread is created solely for streamCapture and exits with it.
        replace(encoder, "            Looper.prepare();", """            Looper.prepare();
            if ("1".equals(System.getenv("SG_DISPLAY_THREAD"))) {
                try {
                    android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_DISPLAY);
                } catch (SecurityException | IllegalArgumentException e) {
                    Ln.d("Display priority unavailable");
                }
            }""")
        replace(encoder, "    public static volatile int requestedRate;", """    public static volatile int requestedRate;
    public static final java.util.concurrent.atomic.AtomicBoolean requestSync = new java.util.concurrent.atomic.AtomicBoolean();""")
        replace(encoder, "            int rate = requestedRate;", """            if (requestSync.getAndSet(false)) {
                android.os.Bundle sync = new android.os.Bundle();
                sync.putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0);
                try {
                    codec.setParameters(sync);
                } catch (RuntimeException e) {
                    Ln.w("SG_SYNC unsupported");
                }
            }
            int rate = requestedRate;""")
    (pkg / "BuildConfig.java").write_text(
        'package com.genymobile.scrcpy; public final class BuildConfig { public static final boolean DEBUG=false; '
        f'public static final String VERSION_NAME="{version}"; }}')
    aidl = src / "aidl"
    for f in aidl.rglob("*.aidl"):
        sp.run([tools / ("aidl.exe" if os.name == "nt" else "aidl"), "-o"+str(java), "-I"+str(aidl),
                "-p"+str(platform / "framework.aidl"), f], cwd=aidl, check=True)
    classes = tmp / "classes"
    classes.mkdir()
    (tmp / "sources").write_text("\n".join(f.relative_to(tmp).as_posix() for f in sorted(java.rglob("*.java"))))
    sp.run(["javac", "-encoding", "UTF-8", "-bootclasspath", platform / "android.jar", "-cp",
            tools / "core-lambda-stubs.jar", "-d", classes, "-source", "1.8", "-target", "1.8", "@sources"],
           cwd=tmp, check=True)
    with zipfile.ZipFile(tmp / "classes.jar", "w") as z:
        for f in sorted(classes.rglob("*.class")):
            z.write(f, f.relative_to(classes))
    d8 = tools / "lib/d8.jar"
    sp.run(["java", "-cp", d8 if d8.exists() else tools / "d8.jar", "com.android.tools.r8.D8",
            "--min-api", "21", "--lib", platform / "android.jar", "--output", tmp, tmp / "classes.jar"], check=True)
    with zipfile.ZipFile(ROOT / ("scrcpy-server-auto-" + version), "w") as z:
        if version == "5.1":
            z.comment = b"ScrcpyGate:sync-frame-v1"
        for name in ("classes.dex", "LICENSE"):
            z.writestr(zipfile.ZipInfo(name), (tmp / name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


if __name__ == "__main__":
    for v in COMMITS:
        with tempfile.TemporaryDirectory() as d:
            build(v, *(Path(a).resolve() for a in sys.argv[1:]), Path(d))
