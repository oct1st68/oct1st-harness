import json
from pathlib import Path
import subprocess
import sys
import unittest


class CliTests(unittest.TestCase):
    def cli(self, *args, code=0, **kwargs):
        result = subprocess.run([sys.executable, str(Path(__file__).with_name("harness.py")), *args],
                                text=True, capture_output=True, **kwargs)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout) if result.stdout else None

    def test_doctor_and_task_listing(self):
        self.assertIn("modules", self.cli("doctor", "--json"))
        self.assertIsInstance(self.cli("task", "list", "--json"), list)

    def test_dispatch_subprocess_falls_back_and_collects_legacy_report(self):
        import os
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with patch.dict(os.environ):
            from test_herdr_role import FAKE_HERDR

        with TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, "HOME": str(root), "HARNESS_HOME": str(root / "harness"),
                   "HERDR_ENV": "1", "HC_TERMINAL_ID": "", "FAKE_LOG": str(root / "backend.jsonl")}
            binary = root / "bin"
            binary.mkdir()
            env["PATH"] = os.pathsep.join((str(binary), os.defpath))
            for name, code in {"herdr": FAKE_HERDR, "pi": "", "claude": ""}.items():
                executable = binary / name
                executable.write_text(f"#!{sys.executable}\n{code}")
                executable.chmod(0o700)
            (root / ".claude/agents").mkdir(parents=True)
            (root / ".claude/agents/planner.md").write_text("Plan")
            project = root / "project"
            project.mkdir()
            subprocess.run(["git", "init", "-q", str(project)], env=env, check=True)
            subprocess.run(["git", "-C", str(project), "-c", "user.name=Test", "-c",
                            "user.email=test@example.com", "commit", "--allow-empty", "-qm", "initial"],
                           env=env, check=True)
            request, acceptance, facts, event = (root / name for name in ("request.md", "acceptance.json", "facts.json", "event.json"))
            request.write_text("plan work")
            acceptance.write_text('[{"id":"A","check":"plan"}]')
            facts.write_text('{"deliverable":"plan-only"}')
            state = root / "harness/state"
            state.mkdir(parents=True)
            (state / "quota.json").write_text(json.dumps({"codex": {"limits": [{"percent": 1}]}}))
            task = self.cli("task", "create", "--resume", "--project", str(project), "--request", str(request),
                            "--acceptance", str(acceptance), "--facts", str(facts), env=env)
            task_id = task["task_id"]
            for kind, payload in (("plan_set", {"steps": {"plan": {"role": "planner"}}}),
                                  ("phase_changed", {"phase": "ready"})):
                event.write_text(json.dumps({"type": kind, "payload": payload}))
                task = self.cli("task", "update", task_id, "--version", str(task["version"]),
                                "--operation", kind, "--file", str(event), env=env)
            terminal_log = Path(env["FAKE_LOG"])
            launched = self.cli("dispatch", task_id, "--no-history", env=env)
            step = launched["steps"]["plan"]
            self.assertEqual(step["provider"], "claude")
            self.assertEqual(launched["fallback_count"], 1)
            calls = [json.loads(line) for line in terminal_log.read_text().splitlines()]
            self.assertTrue(any(call[:2] == ["agent", "start"] for call in calls))
            report = Path(step["terminal"]["report_path"])
            body = json.dumps({"task_id": task_id, "step_id": "plan", "attempt_id": step["attempt_id"],
                               "revision": step["revision"], "scope": None})
            report.write_text(f"REPORT_JSON_BEGIN\n{body}\nREPORT_JSON_END")
            result = self.cli("dispatch", task_id, "--collect", "plan", env=env)
            self.assertEqual(result["steps"]["plan"]["state"], "completed")
