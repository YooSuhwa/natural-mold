import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path

from print.slide_export import apply_chart_labels

LABEL = b'      fontSizePx: size2,\n      color: inside ? "#FFFFFF" : ov?.color ?? "#404040",\n      ...'
BLOCK = 128


def digest(data):
    return hashlib.sha256(data).hexdigest()


def integrity(data):
    return {
        "algorithm": "SHA256",
        "hash": digest(data),
        "blockSize": BLOCK,
        "blocks": [digest(data[i : i + BLOCK]) for i in range(0, len(data), BLOCK)],
    }


def archive(data, broken=False):
    info = integrity(data)
    if broken:
        info["blocks"][0] = "0" * 64
    manifest = {"offset": "4", "size": len(data), "integrity": info}
    for key in ["index.js", "main", "out"]:
        manifest = {"files": {key: manifest}}
    header = json.dumps(manifest).encode()
    size = (len(header) + 3) & ~3
    return (
        struct.pack("<4I", 4, size + 8, size + 4, len(header))
        + header.ljust(size, b"\0")
        + b"prev"
        + data
        + b"next"
    )


class TestSlideExport(unittest.TestCase):
    def test_only_outside_values_inherit_the_chart_color_and_keep_archive_integrity(
        self,
    ):
        script = b"other();" * 12 + LABEL + b"remaining code" * 12
        bundle = archive(script)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "app.asar"
            path.write_bytes(bundle)
            apply_chart_labels(path, digest(bundle))
            updated = path.read_bytes()
            self.assertEqual(len(bundle), len(updated))
            js = updated[-len(script) - 4 : -4]
            self.assertIn(b'inside?"#FFFFFF":ov?.color??model.defaultTextColor??"#404040"', js)
            self.assertEqual(updated, archive(js))
            self.assertTrue(js.startswith(b"other();" * 12))
            self.assertTrue(js.endswith(b"remaining code" * 12))

    def test_unrecognized_ambiguous_or_corrupt_guest_is_never_written(self):
        for data, sha in [
            (archive(LABEL), digest(b"old version")),
            (archive(LABEL * 2), None),
            (archive(b"unknown expression"), None),
            (archive(LABEL + b"more();" * 10, broken=True), None),
        ]:
            with self.subTest(sha=sha), tempfile.TemporaryDirectory() as root:
                path = Path(root) / "app.asar"
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "bar labels"):
                    apply_chart_labels(path, sha or digest(data))
                self.assertEqual(path.read_bytes(), data)
