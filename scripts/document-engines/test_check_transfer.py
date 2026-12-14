import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from check_transfer import verify


def digest(data):
    return hashlib.sha256(data).hexdigest()


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.candidate = self.folder / "trusted.json"
        self.web = self.folder / "web.tar"
        self.files = {"moldy-document-text-1.tgz": b"tested editor"}
        bundle = {
            "web": {"text": {"build": "text-1", "archive": digest(b"tested editor")}}
        }
        for name in ("office", "hangul", "print"):
            root = self.folder / name
            blobs = root / "blobs/sha256"
            blobs.mkdir(parents=True)
            (root / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')

            def blob(data, kind, directory=blobs):
                (directory / digest(data)).write_bytes(data)
                return {
                    "digest": "sha256:" + digest(data),
                    "size": len(data),
                    "mediaType": "application/vnd.oci.image." + kind,
                }

            config = blob(b"{}", "config.v1+json")
            layer = blob(name.encode(), "layer.v1.tar")
            manifest = blob(
                json.dumps({"config": config, "layers": [layer]}).encode(),
                "manifest.v1+json",
            )
            index = blob(
                json.dumps({"manifests": [manifest]}).encode(), "index.v1+json"
            )
            (root / "index.json").write_text(json.dumps({"manifests": [index]}))
            bundle[name] = index["digest"]
        self.candidate.write_text(json.dumps(bundle))
        self.files["candidate.json"] = self.candidate.read_bytes()
        self.pack()

    def pack(self, extra=()):
        with tarfile.open(self.web, "w") as archive:
            for name, data in [*self.files.items(), *extra]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))

    def test_checks_every_returned_image_and_web_archive(self):
        result = verify(self.candidate, self.folder)
        self.assertEqual(result, {"office": 4, "hangul": 4, "print": 4, "web": 1})

    def test_rejects_repackaged_image_even_when_original_blobs_remain(self):
        root = self.folder / "office"
        index = json.loads((root / "index.json").read_text())
        index["manifests"][0]["digest"] = "sha256:" + digest(b"repackaged")
        (root / "index.json").write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, "identity"):
            verify(self.candidate, self.folder)

    def test_rejects_changed_layer_and_symlink(self):
        layer = self.folder / "print/blobs/sha256" / digest(b"print")
        layer.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "digest"):
            verify(self.candidate, self.folder)
        layer.unlink()
        target = self.folder / "other"
        target.write_bytes(b"print")
        layer.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "link"):
            verify(self.candidate, self.folder)

    def test_rejects_changed_missing_or_ambiguous_web_bundle(self):
        for name in list(self.files):
            self.pack([(name, self.files[name])])
            with self.assertRaises(ValueError):
                verify(self.candidate, self.folder)
            original = self.files.pop(name)
            self.pack()
            with self.assertRaises(ValueError):
                verify(self.candidate, self.folder)
            self.files[name] = b"new"
            self.pack()
            with self.assertRaises(ValueError):
                verify(self.candidate, self.folder)
            self.files[name] = original

    def test_rejects_renamed_package_with_identical_contents(self):
        self.files["moldy-document-text-2.tgz"] = self.files.pop(
            "moldy-document-text-1.tgz"
        )
        self.pack()
        with self.assertRaises(ValueError):
            verify(self.candidate, self.folder)
