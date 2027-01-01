from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import task_state
import worktree


class WorktreeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.project = root / "project"
        self.project.mkdir()
        self.state = root / "state"
        self.git("init", "-q")
        (self.project / "file").write_text("old")
        self.git("add", "file")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
        self.task = task_state.create(self.state, {"workspace": {"project": str(self.project)}})

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.project, text=True).strip()

    def test_staged_unstaged_and_untracked_content(self):
        seen = {worktree.fingerprint(self.project)}
        (self.project / "file").write_text("new")
        seen.add(worktree.fingerprint(self.project))
        self.git("add", "file")
        seen.add(worktree.fingerprint(self.project))
        (self.project / "extra").write_text("untracked")
        seen.add(worktree.fingerprint(self.project))
        (self.project / "extra").write_text("changed untracked")
        seen.add(worktree.fingerprint(self.project))
        self.assertEqual(len(seen), 5)

    def test_cache_directory_respects_git_ignore(self):
        initial = worktree.fingerprint(self.project)
        cache = self.project / ".cache"
        cache.mkdir()
        source = cache / "mod.py"
        source.write_text("value = 1")
        self.assertNotEqual(worktree.fingerprint(self.project), initial)

        (self.project / ".git" / "info" / "exclude").write_text("/.cache/\n")
        self.assertEqual(worktree.fingerprint(self.project), initial)
        source.write_text("value = 2")
        self.assertEqual(worktree.fingerprint(self.project), initial)

    def test_cleanup_requires_explicit_permission_and_clean_tree(self):
        task_id = self.task["task_id"]
        result = worktree.create(self.state, self.project, task_id, "HEAD")
        path = Path(result["path"])
        with self.assertRaises(task_state.Blocked):
            worktree.cleanup(self.state, task_id)
        (path / "extra").write_text("keep")
        with self.assertRaises(task_state.Blocked):
            worktree.cleanup(self.state, task_id, authorized=True)
        self.assertEqual((path / "extra").read_text(), "keep")
        (path / "extra").unlink()
        worktree.cleanup(self.state, task_id, authorized=True)
        self.assertFalse(path.exists())

    def test_dirty_and_invalid_base_are_rejected(self):
        with self.assertRaises(ValueError):
            worktree.create(self.state, self.project, self.task["task_id"], "--help")
        (self.project / "file").write_text("dirty")
        with self.assertRaises(task_state.Blocked):
            worktree.create(self.state, self.project, self.task["task_id"], "HEAD")
        self.assertEqual((self.project / "file").read_text(), "dirty")
