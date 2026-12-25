"""Exercise agent setup locally without GitHub access or client changes."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import install
from init_data import plan
from repository import PrivateRepositoryRequired, Unavailable


class InstallTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.target = "fixture-account/synthetic-store"
        self.pin = "a" * 40

    def test_prepare_only_template(self):
        destination = self.base / "store"
        with patch.dict(install.CONFIG, repository=install.PLACEHOLDER):
            result = install.prepare(self.target, destination)
            self.assertFalse(result["remote_writes"])
            with self.assertRaises(ValueError):
                install.prepare(self.target, destination)
        contents = {p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()}
        self.assertEqual(contents, set(install.FILES))
        self.assertEqual(len(contents), len(install.FILES))
        self.assertEqual(json.loads((destination/"v3/config.json").read_text(encoding="utf8"))["repository"],
                         self.target)
        self.assertFalse((destination/".git").exists())
        with patch.dict(install.CONFIG, repository=self.target), self.assertRaises(ValueError):
            install.prepare(self.target, self.base / "again")

    def test_forbid_nested_clients_and_unsafe_targets(self):
        (self.base / ".git").mkdir()
        for directory in (self.base / "client", install.ROOT / "client"):
            with self.assertRaises(ValueError):
                install.outside_project(directory)
        for invalid in ("", "a/..", "example/name/extra", install.PLACEHOLDER):
            with self.assertRaises(ValueError):
                install.render(invalid, self.pin)

    def test_instruction_templates(self):
        long_name = "a"*39 + "/" + "b"*100
        texts = install.render(long_name, self.pin)
        for key, text in texts.items():
            self.assertIn(self.pin, text)
            self.assertIn(long_name, text)
            self.assertNotIn(install.PLACEHOLDER, text)
            self.assertNotIn("APPROVED_CODE_SHA", text)
            self.assertLessEqual(len(text), 5000 if key=="full" else 1500)
        self.assertEqual(texts["full"].count("## "),12)
        self.assertIn("只授权读取", texts["read-only"])
        self.assertIn("回读", texts["compact"])

    @patch("install.GitHub")
    def test_render_only_after_live_checks(self, factory):
        dest = self.base / "client"
        remote = factory.return_value
        remote.verify_owned.return_value.full_name = self.target
        with patch.dict(install.CONFIG, repository=self.target):
            remote.verify_entrypoint.side_effect = PrivateRepositoryRequired()
            with self.assertRaises(PrivateRepositoryRequired):
                install.connect(self.pin, dest)
            self.assertFalse(dest.exists())
            remote.verify_entrypoint.side_effect = None
            remote.head.return_value = "b"*40
            remote.read.return_value = None
            with self.assertRaises(Unavailable):
                install.connect(self.pin, dest)
            self.assertFalse(dest.exists())
            remote.read.side_effect = lambda commit, path: plan()[path]
            report = install.connect(self.pin, dest)
        self.assertFalse(report["remote_writes"])
        self.assertEqual(report["data_commit"], "b"*40)
        config = json.loads((dest/"mcp.json").read_text(encoding="utf8"))
        args = config["mcpServers"]["personal_memory_v3"]["args"]
        self.assertNotIn("--admin", args)
        self.assertIn(self.pin, args)
        self.assertTrue(Path(args[0]).is_file())
        self.assertEqual(len(list(dest.glob("chat-*.txt"))), 3)
        self.assertIn(self.target, (dest/"chat-full.txt").read_text(encoding="utf8"))
