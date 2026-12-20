#!/usr/bin/env python3
"""Offline packaging regression checks. No Android device or audio API is opened."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

from verify import verify


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def changed_apk(self, **entries):
        dest = Path(self.temp.name) / "changed.apk"
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(dest, "w") as out:
            for name in original.namelist():
                out.writestr(name, entries.pop(name, original.read(name)))
            for name, data in entries.items():
                out.writestr(name, data)
        return dest

    def test_built_apk(self):
        with redirect_stdout(StringIO()):
            verify(source, readelf)

    def test_extra_audio_library_rejected(self):
        changed = self.changed_apk(**{"lib/arm64-v8a/libcubebprobe.so": b"unused"})
        with self.assertRaisesRegex(ValueError, "Unexpected APK payload"):
            verify(changed, readelf)

    def test_java_audio_api_rejected(self):
        with zipfile.ZipFile(source) as original:
            dex = original.read("classes.dex")
        changed = self.changed_apk(**{"classes.dex": dex + b"Landroid/media/AudioTrack;"})
        with self.assertRaisesRegex(ValueError, "Unexpected DEX"):
            verify(changed, readelf)


if __name__ == "__main__":
    source, readelf = Path(sys.argv[1]), sys.argv[2]
    unittest.main(argv=[sys.argv[0]])
