import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_cli


BACKEND = r"""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
command = args[:2]
log = Path(os.environ["FAKE_LOG"])
with log.open("a") as stream:
    stream.write(json.dumps(args) + "\n")
if command == ["pane", "split"]:
    if os.environ.get("FAIL_OPEN"):
        sys.exit(1)
    print('{"result":{"pane":{"pane_id":"w:p"}}}')
elif command == ["agent", "get"]:
    if os.environ.get("LOOKUP_ERROR"):
        sys.exit(os.environ["LOOKUP_ERROR"])
    print('{"result":{"type":"agent_info","agent":{"agent_status":"done"}}}')
elif command == ["agent", "read"] and "visible" not in args:
    events = [json.loads(line) for line in log.read_text().splitlines()]
    prompt = next(row[3] for row in reversed(events) if row[:2] == ["agent", "prompt"])
    if os.environ.get("BAD_REPORT"):
        print("not a JSON report")
    else:
        _, _, tail = prompt.partition("REPORT_JSON_BEGIN\n")
        assert tail, prompt
        template, _, _ = tail.partition("\nREPORT_JSON_END")
        report = json.loads(template)
        for item in report["evidence"]:
            item["passed"] = True
            item["detail"] = "Observed passing fixture assertion"
        if "output_revision" in report and os.environ.get("WRITE_FIX"):
            from worktree import fingerprint
            cwd = Path(os.environ["FAKE_PROJECT"])
            path = cwd / "fix.py"
            path.write_text("fixed = True\n")
            cache = cwd / "__pycache__"
            cache.mkdir(exist_ok=True)
            (cache / "fix.pyc").write_bytes(b"generated")
            report["output_revision"] = fingerprint(cwd, [path])
            for item in report["evidence"]:
                item["revision"] = report["output_revision"]
        print("REPORT_JSON_BEGIN")
        print(json.dumps(report))
        print("REPORT_JSON_END")
"""


class WorkflowRepairTests(unittest.TestCase):
    cli = test_cli.CliTests.cli

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = self.root / "home"
        home.mkdir()
        (home / ".claude/agents").mkdir(parents=True)
        for role in ("scout", "worker", "reviewer", "planner", "arch", "verifier"):
            (home / ".claude/agents" / f"{role}.md").write_text(role)
        self.project = self.root / "project"
        self.project.mkdir()
        binary = self.root / "bin"
        binary.mkdir()
        for name, source in (("herdr", BACKEND), ("claude", "")):
            executable = binary / name
            executable.write_text(f"#!{sys.executable}\n{source}")
            executable.chmod(0o700)
        self.env = {**os.environ, "HOME": str(home), "HERDR_ENV": "1", "HC_TERMINAL_ID": "",
                    "PATH": os.pathsep.join((str(binary), os.defpath)), "HARNESS_HOME": str(home / "harness"),
                    "FAKE_LOG": str(self.root / "backend.jsonl"), "FAKE_PROJECT": str(self.project)}
        subprocess.run(["git", "init", "-q", str(self.project)], env=self.env, check=True)
        subprocess.run(["git", "-C", str(self.project), "-c", "user.name=Test", "-c",
                        "user.email=test@example.com", "commit", "--allow-empty", "-qm", "initial"],
                       env=self.env, check=True)

    def file(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value) if not isinstance(value, str) else value)
        return str(path)

    def command(self, *args, **options):
        return self.cli(*args, env=self.env, **options)

    def create(self, *, resume=True, **facts):
        return self.command("task", "create", *(["--resume"] if resume else []),
                            "--project", str(self.project), "--request",
                            self.file("request.md", "Observe the failing fixture, fix it and verify."),
                            "--acceptance", self.file("accept.json", [{"id": "R", "check": "fixture passes"}]),
                            "--facts", self.file("facts.json", facts))

    def update(self, task, kind, payload, code=0):
        return self.command("task", "update", task["task_id"], "--version", str(task["version"]),
                            "--operation", f"{kind}-{task['version']}", "--file",
                            self.file("event.json", {"type": kind, "payload": payload}), code=code)

    def plan(self, task, roles):
        previous = []
        steps = {}
        for key, role in roles:
            steps[key] = {"role": role, "dependencies": previous, "owned_paths": ["fix.py"] if role == "worker" else []}
            previous = [key]
        task = self.update(task, "plan_set", {"steps": steps})
        return self.update(task, "phase_changed", {"phase": "ready"})

    def accept(self, task, check):
        return self.command("task", "accept", task["task_id"], "--check", check, "--detail",
                            f"Observed {check} for the fixture", "--version", str(task["version"]),
                            "--operation", check)

    def run_journey(self, critical):
        facts = {"task_type": "bug", "scope": "multi-module"}
        if critical:
            facts["risk"] = ["credentials"]
        task = self.create(resume=False, **facts)
        self.assertEqual(task["lane"], "critical" if critical else "complex")
        roles = [("investigate", "investigator")]
        if critical:
            roles.append(("design", "arch"))
        roles += [("planning", "planner"), ("implement", "worker"), ("review", "reviewer"), ("verify", "verifier")]
        task = self.plan(task, roles)
        task = self.accept(task, "spec")
        self.env["WRITE_FIX"] = "1"
        for step, _ in roles:
            task = self.command("dispatch", task["task_id"])
            self.assertEqual(task["steps"][step]["state"], "running", task)
            task = self.command("dispatch", task["task_id"], "--collect", step)
            self.assertEqual(task["steps"][step]["state"], "completed", task)
        task = self.update(task, "phase_changed", {"phase": "checking"})
        if critical:
            task = self.accept(task, "rollback")
        task = self.accept(task, "acceptance")
        revision = self.command("task", "revision", task["task_id"], "--json")
        finished = self.command("task", "finish", task["task_id"], "--version", str(task["version"]),
                                "--operation", "finish", "--revision", revision)
        self.assertEqual(finished["phase"], "completed")
        self.assertTrue(finished["steps"]["investigate"]["terminal"]["identity"].startswith("scout-"))
        self.assertEqual((self.project / "fix.py").read_text(), "fixed = True\n")
        self.assertTrue((self.project / "__pycache__" / "fix.pyc").is_file())

    def test_complex_completes_with_marker_wrapped_reports_from_packet(self):
        self.run_journey(False)

    def test_critical_completes_with_marker_wrapped_reports_from_packet(self):
        self.run_journey(True)

    def test_bad_report_fails_and_cancel_releases_slot(self):
        task = self.plan(self.create(), [("a", "worker")])
        self.env["BAD_REPORT"] = "1"
        task = self.command("dispatch", task["task_id"])
        second = self.plan(self.create(), [("b", "worker")])
        paused = self.command("dispatch", second["task_id"], "--limit", "1")
        self.assertEqual(paused["steps"]["b"]["state"], "pending")
        self.command("task", "cancel", task["task_id"], "--version", str(task["version"]), "--operation", "cancel")
        second = self.command("dispatch", second["task_id"], "--limit", "1")
        self.assertEqual(second["steps"]["b"]["state"], "running")
        second = self.command("dispatch", second["task_id"], "--collect", "b")
        self.assertEqual(second["steps"]["b"]["state"], "failed")

    def test_task_update_cannot_create_evidence_or_reservations(self):
        task = self.plan(self.create(), [("a", "worker")])
        for event in ("step_reserved", "step_launched", "report_collected", "check_recorded", "reconciled",
                      "role_evidence_imported", "failure_recorded", "fallback_selected"):
            with self.subTest(event=event):
                self.update(task, event, {"evidence": [{"id": "review", "passed": True}]}, code=2)
        self.assertEqual(self.command("task", "show", task["task_id"])["version"], task["version"])

    def test_manual_evidence_needs_authentic_archive_and_matching_role(self):
        task = self.create(deliverable="plan-only")
        fixture = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="herdr-role-", dir="/tmp")))
        packet = fixture / "packet.md"
        report = fixture / "report.md"
        revision = task["workspace"]["revision"]
        body = {"task_id": task["task_id"], "revision": revision,
                "evidence": [{"id": "plan", "revision": revision, "passed": True, "detail": "fixture plan"}]}
        packet.write_text(f"REPORT_JSON_BEGIN\n{json.dumps(body)}\nREPORT_JSON_END\n")
        report.write_text(json.dumps(body))
        args = ("task", "evidence", task["task_id"], "--version", str(task["version"]),
                "--operation", "import", "--file", str(report))
        self.command(*args, code=2)
        launcher = Path(__file__).with_name("herdr_role.py")
        subprocess.run([sys.executable, str(launcher), "planner", str(packet), str(report),
                        "--cwd", str(self.project), "--engine", "claude"],
                       env=self.env, capture_output=True, text=True, check=True)
        import hashlib

        receipt = Path(self.env["HARNESS_HOME"]) / "state/role-reports" / (
            hashlib.sha256(os.fsencode(report)).hexdigest() + ".json")
        authentic = json.loads(receipt.read_text())
        for changed in ({"actor": "fake-planner"}, {"role": "lead", "actor": "fake-lead"}):
            receipt.write_text(json.dumps({**authentic, **changed}))
            self.command(*args, code=4)
        receipt.write_text(json.dumps(authentic))
        self.assertEqual(self.command(*args)["evidence"][0]["role"], "planner")
        report.write_text(json.dumps({**body, "extra": "local edit"}))
        self.command(*args, code=4)

    def test_workspace_cooldown_and_quota_probe_use_real_state(self):
        executable = self.root / "bin/pi"
        executable.write_text(f"#!{sys.executable}\n")
        executable.chmod(0o700)
        quota = self.root / "bin/omarchy-agent-usage-agy"
        quota.write_text(f"#!{sys.executable}\nprint('{{\"limits\":[{{\"percent\":1}}]}}')\n")
        quota.chmod(0o700)
        self.command("pi", "failed", "pi", cwd=self.project)
        self.command("pi", "failed", "pi", cwd=self.project)
        self.command("pi", "failed", "pi", cwd=self.project)
        subprocess.run([sys.executable, str(Path(__file__).with_name("harness.py")), "refresh"],
                       cwd=self.project, env=self.env, capture_output=True, text=True, check=True)
        state = Path(self.env["HARNESS_HOME"]) / "state"
        self.assertEqual(json.loads((state / "quota.json").read_text())["agy"]["limits"], [{"percent": 1}])
        task = self.plan(self.create(), [("a", "worker")])
        launched = self.command("dispatch", task["task_id"])
        self.assertEqual(launched["steps"]["a"]["provider"], "claude")
        excluded = launched["steps"]["a"]["selection"]["excluded"]
        self.assertIn({"provider": "pi", "model": "teamorouter/deepseek-flash-1017", "reason": "unavailable"}, excluded)

    def test_dead_launch_releases_slot_through_each_entry_point(self):
        for error, value in (("FAIL_OPEN", "1"), ("LOOKUP_ERROR", "no such terminal")):
            for action in ("collect", "resume", "cancel"):
                with self.subTest(error=error, action=action):
                    task = self.plan(self.create(), [("a", "worker")])
                    self.env[error] = value
                    task = self.command("dispatch", task["task_id"])
                    version = ("--version", str(task["version"]), "--operation", action)
                    if action == "collect":
                        task = self.command("dispatch", task["task_id"], "--collect", "a")
                    elif action == "resume":
                        task = self.command("task", action, task["task_id"], *version,
                                            "--file", self.file("observations.json", {}))
                    else:
                        task = self.command("task", action, task["task_id"], *version)
                    del self.env[error]
                    self.assertEqual(task["steps"]["a"]["state"], "cancelled" if action == "cancel" else "failed")
                    second = self.plan(self.create(), [("b", "worker")])
                    second = self.command("dispatch", second["task_id"], "--limit", "1")
                    self.assertEqual(second["steps"]["b"]["state"], "running")
                    self.command("task", "cancel", second["task_id"], "--version", str(second["version"]),
                                 "--operation", "cancel")

    def test_unreachable_terminal_requires_confirmed_abandonment(self):
        task = self.command("dispatch", self.plan(self.create(), [("a", "worker")])["task_id"])
        Path(task["steps"]["a"]["terminal"]["report_path"]).unlink()
        self.env["LOOKUP_ERROR"] = "connection refused"
        task = self.command("task", "resume", task["task_id"], "--version", str(task["version"]),
                            "--operation", "resume", "--file", self.file("observations.json", {}))
        self.assertEqual(task["steps"]["a"]["state"], "uncertain")
        args = ("task", "abandon", task["task_id"], "a", "--version", str(task["version"]),
                "--operation", "abandon")
        self.command(*args, code=2)
        abandoned = self.command(*args, "--yes")
        self.assertEqual(abandoned["steps"]["a"]["state"], "failed")
        self.assertEqual(self.command(*args, "--yes")["version"], abandoned["version"])

    def test_missing_terminal_checks_owned_diff(self):
        task = self.command("dispatch", self.plan(self.create(), [("a", "worker")])["task_id"])
        Path(task["steps"]["a"]["terminal"]["report_path"]).unlink()
        self.env["LOOKUP_ERROR"] = "no such terminal"
        (self.project / "unrelated.py").touch()
        task = self.command("task", "resume", task["task_id"], "--version", str(task["version"]),
                            "--operation", "resume", "--file", self.file("observations.json", {}))
        self.assertEqual(task["steps"]["a"]["state"], "failed")

    def test_changed_worker_diff_holds_dead_terminal(self):
        task = self.plan(self.create(), [("a", "worker")])
        self.env["LOOKUP_ERROR"] = "no such terminal"
        task = self.command("dispatch", task["task_id"])
        (self.project / "fix.py").write_text("partial = True")
        task = self.command("dispatch", task["task_id"], "--collect", "a")
        self.assertEqual(task["steps"]["a"]["state"], "uncertain")
        task = self.command("task", "resume", task["task_id"], "--version", str(task["version"]),
                            "--operation", "resume", "--file", self.file("observations.json", {}))
        self.assertEqual(task["steps"]["a"]["state"], "uncertain")
        self.command("task", "cancel", task["task_id"], "--version", str(task["version"]),
                     "--operation", "cancel", code=3)

    def test_stale_quota_probes_provider(self):
        import time

        for name, script in (("agy", ""), ("omarchy-agent-usage-agy", """print('{"limits":[{"percent":1}]}')""")):
            binary = self.root / "bin" / name
            binary.write_text(f"#!{sys.executable}\n{script}\n")
            binary.chmod(0o700)
        state = Path(self.env["HARNESS_HOME"]) / "state"
        state.mkdir(parents=True)
        (state / "quota.json").write_text(json.dumps({"agy": {"updated_at": time.time() - 601,
                                                             "limits": [{"percent": 0.01}]}}))
        task = self.command("dispatch", self.plan(self.create(), [("review", "reviewer")])["task_id"])
        self.assertEqual(task["steps"]["review"]["provider"], "claude")
