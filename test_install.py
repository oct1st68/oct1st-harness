from pathlib import Path
import subprocess
import sys
import tarfile
import json
from tempfile import TemporaryDirectory
import unittest

import install


class InstallTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        repo = Path(__file__).resolve().parent
        tree = self.home / "baseline"
        with tarfile.open(repo / "tests/fixtures/flow-baseline.tar.gz") as archive:
            archive.extractall(tree, filter="data")
        for target, source in install.FILES.items():
            if target in install.BASELINE["absent"]:
                continue
            path = self.home / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((tree / source).read_bytes())
            path.chmod(int(install.BASELINE["files"][target]["mode"], 8))
        for directory, record in install.BASELINE["directories"].items():
            path = self.home / directory
            path.mkdir(exist_ok=True, parents=True)
            path.chmod(int(record["mode"], 8))

    def test_s30_rollback_restores_original_bytes(self):
        path = self.home / ".claude/harness/harness.py"
        before = path.read_bytes()
        repo = Path(__file__).resolve().parent
        result = subprocess.run([sys.executable, str(repo / "install.py"), "--home", str(self.home)],
                                capture_output=True, text=True, check=True)
        backup = result.stdout.strip()
        self.assertNotEqual(path.read_bytes(), before)
        subprocess.run([sys.executable, str(repo / "rollback.py"), "--home", str(self.home), "--backup", backup],
                       capture_output=True, text=True, check=True)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((path.parent / "task_state.py").exists())

    def test_preflight_rejects_drift(self):
        path = self.home / ".claude/harness/harness.py"
        path.write_text("drift")
        with self.assertRaises(ValueError):
            install.install(self.home)
        self.assertEqual(path.read_text(), "drift")

    def test_smoke_failure_rolls_back(self):
        from unittest.mock import patch

        path = self.home / ".claude/harness/harness.py"
        original = path.read_bytes()
        with patch.object(install, "smoke", side_effect=[None, ValueError("smoke failure")]):
            with self.assertRaisesRegex(ValueError, "smoke failure"):
                install.install(self.home)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((path.parent / "task_state.py").exists())

    def test_post_install_changes_block_rollback_before_restoring(self):
        path = self.home / ".claude/harness/harness.py"
        backup = install.install(self.home)
        path.write_text("local edit")
        with self.assertRaisesRegex(ValueError, "changed target"):
            install.rollback(self.home, backup)
        self.assertEqual(path.read_text(), "local edit")
        self.assertTrue((path.parent / "task_state.py").exists())

    def test_interrupted_replacement_is_recovered_on_next_install(self):
        from unittest.mock import patch

        target = self.home / ".claude/harness/policy.py"
        atomic = install.atomic

        def interrupt(path, data, mode=0o600):
            atomic(path, data, mode)
            if path == target:
                raise KeyboardInterrupt

        with patch.object(install, "atomic", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                install.install(self.home)
        self.assertFalse(target.exists())
        first = next((self.home / ".flow-releases").glob("release-*"))
        second = install.install(self.home)
        self.assertNotEqual(first, second)
        self.assertEqual(json.loads((first / "manifest.json").read_text())["phase"], "rolled_back")
        install.rollback(self.home, second)
        self.assertFalse(target.exists())


    def test_rollback_recovers_an_installing_manifest(self):
        backup = install.install(self.home)
        path = backup / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["phase"] = "installing"
        install.save(backup, manifest)
        install.rollback(self.home, backup)
        self.assertFalse((self.home / ".claude/harness/policy.py").exists())

    def test_upgrade_and_force_keep_local_edits(self):
        first = install.install(self.home)
        second = install.install(self.home)
        self.assertNotEqual(first, second)
        relative = Path(".claude/harness/harness.py")
        (self.home / relative).write_text("user edit")
        install.rollback(self.home, second, force=True)
        self.assertEqual((second / "local-edits" / relative).read_text(), "user edit")
        install.rollback(self.home, first)
        self.assertFalse((self.home / ".claude/harness/policy.py").exists())
