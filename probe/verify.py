#!/usr/bin/env python3
"""Verify the shipped diagnostic's payload, native dependencies and OpenSL interface calls."""
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile


def verify(apk, readelf, native_source=None):
    src = Path(__file__).resolve().parent
    native = (Path(native_source) if native_source else src / "probe.c").read_text()
    allowed_slots = {
        "Destroy", "Realize", "GetInterface", "CreateOutputMix", "CreateAudioPlayer",
        "SetConfiguration", "RegisterCallback", "GetState", "GetPlayState", "GetConfiguration",
        "NewStringUTF", "NewIntArray", "SetIntArrayRegion",
    }
    used_slots = set(re.findall(r"->\s*(\w+)", native))
    if used_slots != allowed_slots:
        raise ValueError(f"Review interface use. Added {used_slots - allowed_slots}, missing {allowed_slots - used_slots}")
    if any(name in native for name in ("SetPlayState", "Enqueue", "AAudio", "dlopen", "dlsym")):
        raise ValueError("Native source contains an unreviewed API")
    ns = "{http://schemas.android.com/apk/res/android}"
    manifest = ET.parse(src / "AndroidManifest.xml").getroot()
    activities = manifest.findall("application/activity")
    if (manifest.get("package") != "org.mozilla.audiocreate.rates" or len(activities) != 1
            or set(child.tag for child in manifest.find("application")) != {"activity"}
            or activities[0].get(ns + "permission") != "android.permission.DUMP"
            or manifest.findall("uses-permission")):
        raise ValueError("Unexpected application identity, components or permissions")
    with zipfile.ZipFile(apk) as archive:
        if archive.testzip() is not None:
            raise ValueError("Damaged APK")
        payload = {n for n in archive.namelist() if not n.startswith("META-INF/")}
        so = "lib/arm64-v8a/libopenslcreate.so"
        if payload != {"AndroidManifest.xml", "classes.dex", "resources.arsc", so}:
            raise ValueError(f"Unexpected APK payload: {sorted(payload)}")
        program = archive.read(so)
        dex = archive.read("classes.dex")
    if (not dex.startswith(b"dex\n") or any(name in dex for name in
            (b"Landroid/media/", b"Landroid/webkit/", b"MediaPlayer", b"PlatformTone", b"DexClassLoader"))):
        raise ValueError("Unexpected DEX content")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "probe.so"
        path.write_bytes(program)
        dynamic = subprocess.check_output([readelf, "-Wd", str(path)], text=True)
        needed = set(re.findall(r"\(NEEDED\).*?\[([^]]+)\]", dynamic))
        if "libOpenSLES.so" not in needed or needed - {"libOpenSLES.so", "libc.so", "libdl.so", "libm.so"}:
            raise ValueError(f"Unexpected native dependencies: {needed}")
        symbols = subprocess.check_output([readelf, "--dyn-syms", "-W", str(path)], text=True)
        undefined = {line.split()[-1].split("@")[0] for line in symbols.splitlines()
                     if re.search(r"\bUND\s+\S+", line)}
        required = {"slCreateEngine", "SL_IID_ENGINE", "SL_IID_BUFFERQUEUE", "SL_IID_VOLUME",
                    "SL_IID_ANDROIDCONFIGURATION", "SL_IID_PLAY"}
        runtime = {"__cxa_finalize", "__cxa_atexit", "__register_atfork", "__stack_chk_fail",
                   "snprintf", "memset", "memcpy", "__memcpy_chk", "__vsnprintf_chk", "vsnprintf"}
        if not required <= undefined or undefined - required - runtime:
            raise ValueError(f"Unexpected imported symbols: {undefined - required - runtime} / missing {required - undefined}")
    print(f"Verified isolated payload and allowlisted OpenSL calls. APK SHA-256 {hashlib.sha256(apk.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), sys.argv[2], *sys.argv[3:])
