import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import deploy


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.enterContext(patch.object(deploy, "STORE", self.root / "store"))
        self.enterContext(patch.object(deploy, "ROOT", self.root))
        self.enterContext(patch.object(deploy.candidate, "reader_hash", return_value="reader"))
        self.images = self.enterContext(patch.object(deploy.candidate, "require_images"))
        self.docker = self.enterContext(
            patch.object(deploy.subprocess, "run", side_effect=self.run_docker)
        )
        self.enterContext(patch("builtins.print"))
        self.source = self.root / "input"
        self.source.mkdir()
        pins = self.root / "frontend/src/lib/api"
        pins.mkdir(parents=True)
        self.web = {"protocol": 1, "rhwp": deploy.candidate.RHWP}
        for name in deploy.WEB:
            archive = self.source / f"moldy-document-{name}-1.tgz"
            archive.write_text(name)
            pin = {"build": name + "-1", "archive": deploy.checksum(archive)}
            (pins / f"{name}-engine.json").write_text(json.dumps(pin))
            self.web[name] = pin

    def run_docker(self, args, **kwargs):
        if args[1:3] == ["image", "save"]:
            Path(args[4]).write_bytes(b"images")
        elif args[1] == "compose":
            self.env = kwargs["env"]
        return deploy.subprocess.CompletedProcess(args, 0)

    def pack(self, version):
        data: dict[str, object] = dict.fromkeys(
            ("sheet_charts", "slide_charts", "hangul_pdf", "hangul_import"), True
        )
        data.update(dict.fromkeys(deploy.ENGINES, "sha256:" + version * 64))
        data.update({"reader": "reader", "web": self.web})
        raw = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
        (self.source / "candidate.json").write_bytes(raw)
        kit = self.root / version
        deploy.pack(self.source, kit)
        return kit, deploy.checksum(kit / "bundle.json")

    def test_reinstall_keeps_previous_and_can_recover_from_broken_active_files(self):
        first = self.pack("a")
        second = self.pack("b")
        deploy.install(*first)
        old = deploy.pointer()["current"]
        deploy.install(*second)
        deploy.install(*second)
        current = deploy.pointer()["current"]
        self.assertEqual(deploy.pointer()["previous"], old)
        deploy.compose(["config"])
        self.assertEqual(self.env["MOLDY_DOC_PRINT"], "sha256:" + "b" * 64)
        (deploy.STORE / current / "moldy-document-text-1.tgz").write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "package changed"):
            deploy.compose(["up"])
        deploy.select(old)
        self.assertEqual(deploy.pointer()["current"], old)

    def test_bad_transfer_never_loads_images_or_changes_selection(self):
        deploy.install(*self.pack("a"))
        before = deploy.pointer()
        kit, digest = self.pack("b")
        self.docker.reset_mock()
        with self.assertRaisesRegex(ValueError, "manifest"):
            deploy.install(kit, "0" * 64)
        (kit / "images.tar").write_bytes(b"incomplete")
        with self.assertRaisesRegex(ValueError, "Damaged"):
            deploy.install(kit, digest)
        self.docker.assert_not_called()
        self.assertEqual(deploy.pointer(), before)

    def test_unsupported_reader_and_missing_image_leave_current_bundle_active(self):
        deploy.install(*self.pack("a"))
        before = deploy.pointer()
        kit, digest = self.pack("b")
        with patch.object(deploy.candidate, "reader_hash", return_value="next"):
            with self.assertRaisesRegex(ValueError, "reader"):
                deploy.install(kit, digest)
        self.images.side_effect = SystemExit("Missing")
        with self.assertRaisesRegex(SystemExit, "Missing"):
            deploy.install(kit, digest)
        self.assertEqual(deploy.pointer(), before)

    def test_auto_uses_only_verified_installation_and_respects_emergency_off(self):
        with patch.dict(deploy.os.environ, {}, clear=True):
            deploy.compose(["config"], auto=True)
            self.assertNotIn("docker-compose.editor.yml", self.docker.call_args.args[0])
            deploy.install(*self.pack("c"))
            deploy.compose(["config"], auto=True)
            self.assertIn("docker-compose.editor.yml", self.docker.call_args.args[0])
            deploy.os.environ["DOCUMENT_EDITOR_BUILD"] = "off"
            deploy.compose(["config"], auto=True)
            self.assertNotIn("docker-compose.editor.yml", self.docker.call_args.args[0])
            del deploy.os.environ["DOCUMENT_EDITOR_BUILD"]
            (deploy.STORE / deploy.pointer()["current"] / "moldy-document-word-1.tgz").write_bytes(
                b"x"
            )
            deploy.compose(["config"], auto=True)
            self.assertNotIn("docker-compose.editor.yml", self.docker.call_args.args[0])
            self.assertNotIn("MOLDY_DOC_BUNDLE", self.env)

    def test_auto_missing_image_and_strict_start(self):
        with patch.dict(deploy.os.environ, {}, clear=True):
            deploy.install(*self.pack("d"))
            before = deploy.pointer()
            self.images.side_effect = SystemExit("Missing")
            deploy.compose(["config"], auto=True)
            self.assertNotIn("docker-compose.documents.yml", self.docker.call_args.args[0])
            deploy.os.environ["DOCUMENT_EDITOR_BUILD"] = "on"
            with self.assertRaisesRegex(SystemExit, "Missing"):
                deploy.compose(["up"], auto=True)
            self.assertEqual(before, deploy.pointer())

    def test_reinstall_repairs_current_without_losing_rollback(self):
        deploy.install(*self.pack("a"))
        first = deploy.pointer()["current"]
        active = self.pack("b")
        deploy.install(*active)
        current = deploy.pointer()["current"]
        (deploy.STORE / current / "moldy-document-word-1.tgz").write_bytes(b"damaged")
        deploy.install(*active)
        self.assertEqual(deploy.pointer(), {"current": current, "previous": first})
        deploy.selected(current)
        self.assertEqual(len(list(deploy.STORE.glob("damaged-*"))), 1)
