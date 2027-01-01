import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

import harness
import herdr_role
import tracker
import worktree


class WorkflowScenarios(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.state = self.root / "state"
        for key, value in {"STATE": self.state, "LEDGER": self.state / "ledger.jsonl"}.items():
            change = patch.object(harness, key, value)
            change.start()
            self.addCleanup(change.stop)
        import lead

        original_own = lead.own
        ownership = patch.object(lead, "own", side_effect=lambda path: (
            not path.is_relative_to(self.project) and original_own(path)
        ))
        ownership.start()
        self.addCleanup(ownership.stop)
        self.git("init", "-q")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-qm", "initial")
        self.request = self.file("request.md", "change")
        self.acceptance = self.file("acceptance.json", [{"id": "A", "check": "passes"}])

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.project, check=True, capture_output=True)

    def file(self, name, value):
        path = self.root / name
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return str(path)

    def cli(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            result = harness.main(list(args))
        self.assertEqual(result, code, stderr.getvalue())
        return json.loads(stdout.getvalue()) if stdout.getvalue() else None

    def create(self, *, resume=True, **facts):
        return self.cli("task", "create", "--request", self.request, "--acceptance", self.acceptance,
                        "--project", str(self.project), "--facts", self.file("facts.json", facts), "--json",
                        *(["--resume"] if resume else []))

    def update(self, task, operation, kind, **payload):
        return self.cli("task", "update", task["task_id"], "--version", str(task["version"]),
                        "--operation", operation, "--file", self.file("event.json", {"type": kind, "payload": payload}))

    def plan(self, steps, **facts):
        task = self.create(**facts)
        task = self.update(task, "plan", "plan_set", steps=steps)
        return self.update(task, "ready", "phase_changed", phase="ready")

    def hook(self, kind, **event):
        with patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch("sys.stdin", io.StringIO(json.dumps({
            "session_id": "test", "cwd": str(self.project), **event,
        }))):
            return self.cli("hook", kind) if kind == "pretool" else self.prompt_hook(kind)

    def prompt_hook(self, kind):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(harness.main(["hook", kind]), 0)

    def prompt(self, prompt="/flow"):
        self.hook("prompt", prompt=prompt)

    def tool(self, name, **args):
        result = self.hook("pretool", tool_name=name, tool_input=args)
        return None if result is None else result["hookSpecificOutput"]["permissionDecision"]

    def fake_dispatch(self, task, *flags, launch=None, collect=None, selector=None):
        def execute(_, job):
            return {"backend": "app", "identity": job["step_id"], "delivery_status": "sent",
                    "report_path": job["report_path"]}

        with patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch.object(
            herdr_role.DispatchAdapter, "launch", launch or execute
        ), patch.object(herdr_role.DispatchAdapter, "inspect", return_value={"status": "complete"}):
            context = patch.object(harness, "route_provider", return_value=selector) if selector is not None else patch.object(
                herdr_role.DispatchAdapter, "select", return_value=None)
            with context:
                return self.cli("dispatch", task["task_id"], *flags, *(["--collect", collect] if collect else []))

    def test_s01_instant_has_no_checkpoint(self):
        self.assertEqual(self.create(task_type="question", scope="narrow")["lane"], "instant")
        self.assertEqual(self.cli("task", "list"), [])

    def test_s02_bounded_read(self):
        self.prompt()
        for name in ("a.py", "b.py", "c.py"):
            path = self.project / name
            path.write_text("pass")
            self.assertIsNone(self.tool("Read", file_path=str(path), limit=100))

    def test_s03_budget_exhaustion(self):
        self.prompt()
        path = self.project / "a.py"
        path.write_text("pass")
        self.assertIsNone(self.tool("Read", file_path=str(path), limit=300))
        self.assertEqual(self.tool("Read", file_path=str(path), limit=1), "deny")

    def test_s04_new_prompt_resets_budget(self):
        self.test_s03_budget_exhaustion()
        self.prompt("continue")
        self.assertIsNone(self.tool("Read", file_path=str(self.project / "a.py"), limit=300))

    def test_s05_relay_keeps_budget(self):
        self.test_s03_budget_exhaustion()
        self.prompt('<hc from="t2">turn</hc>')
        self.assertEqual(self.tool("Read", file_path=str(self.project / "a.py"), limit=1), "deny")

    def test_s06_lead_edit_is_denied(self):
        self.prompt()
        self.assertEqual(self.tool("Write", file_path=str(self.project / "a.py"), content="pass"), "deny")

    def test_s07_fast_needs_no_planner(self):
        task = self.plan({"one": {"role": "worker", "owned_paths": ["a.py"]},
                          "lead": {"role": "lead", "dependencies": ["one"]}},
                         task_type="text", scope="local", difficulty="low")
        self.assertEqual(task["lane"], "fast")

        def launch(_, job):
            fields = ("task_id", "step_id", "attempt_id", "revision", "scope")
            packet = Path(job["packet_path"]).read_text()
            report = json.loads(packet.split("REPORT_JSON_BEGIN\n", 1)[1].split("\nREPORT_JSON_END", 1)[0])
            for item in report["evidence"]:
                item["passed"] = True
            Path(job["report_path"]).write_text(f"REPORT_JSON_BEGIN\n{json.dumps(report)}\nREPORT_JSON_END")
            return {"backend": "app", "identity": job["step_id"], "report_path": job["report_path"], "delivery_status": "sent"}

        for step in ("one", "lead"):
            self.fake_dispatch(task, launch=launch)
            task = self.fake_dispatch(task, collect=step)
        task = self.update(task, "checking", "phase_changed", phase="checking")
        self.assertEqual(self.finish(task)["phase"], "completed")

    def test_s08_standard_requires_review(self):
        task = self.plan({}, task_type="bug")
        task = self.update(task, "check", "phase_changed", phase="checking")
        self.finish(task, code=3)

    def finish(self, task, *, code=0):
        return self.cli("task", "finish", task["task_id"], "--version", str(task["version"]),
                        "--operation", "finish", "--revision", worktree.fingerprint(self.project), code=code)

    def test_untracked_cache_keeps_workspace_revision(self):
        revision = worktree.fingerprint(self.project)
        cache = self.project / "__pycache__"
        cache.mkdir()
        (cache / "a.pyc").write_bytes(b"generated")
        self.assertEqual(worktree.fingerprint(self.project), revision)

    def test_fast_and_standard_only_track_on_resume_request(self):
        for difficulty, lane in (("low", "fast"), ("medium", "standard")):
            facts = {"task_type": "typo", "scope": "local", "difficulty": difficulty}
            self.assertEqual(self.create(resume=False, **facts)["lane"], lane)
            self.assertEqual(self.cli("task", "list"), [])
        self.assertIn("task_id", self.create())

    def accept(self, task, check, detail="Observed the required evidence", *, code=0):
        return self.cli("task", "accept", task["task_id"], "--check", check, "--detail", detail,
                        "--version", str(task["version"]), "--operation", f"{check}-{task['version']}", code=code)

    def test_lead_acceptance_rejects_invalid_and_stale_evidence(self):
        task = self.plan({}, task_type="feature", scope="multi-module")
        self.prompt()
        command = f'harness task accept {task["task_id"]} --check spec --detail written --version 3 --operation spec'
        self.assertIsNone(self.tool("Bash", command=command))
        self.accept(task, "review", code=2)
        self.accept(task, "spec", "  ", code=2)
        with patch.dict(os.environ, HARNESS_ROLE="worker"):
            self.accept(task, "acceptance", code=3)
        accepted = self.accept(task, "acceptance")
        self.assertEqual(self.accept(task, "acceptance"), accepted)
        self.assertEqual(accepted["evidence"][-1]["revision"],
                         self.cli("task", "revision", task["task_id"], "--json"))
        (self.project / "other.py").write_text("changed = True\n")
        self.assertNotEqual(accepted["evidence"][-1]["revision"],
                            self.cli("task", "revision", task["task_id"], "--json"))

    def test_lead_can_finish_plan_only_without_a_planner_step(self):
        task = self.plan({}, deliverable="plan-only")
        task = self.accept(task, "plan")
        task = self.update(task, "checking", "phase_changed", phase="checking")
        self.assertEqual(self.finish(task)["phase"], "completed")

    def test_finish_journeys_with_worker_artifacts(self):
        def launch(_, job):
            packet = Path(job["packet_path"]).read_text()
            report = json.loads(packet.split("REPORT_JSON_BEGIN\n", 1)[1].split("\nREPORT_JSON_END", 1)[0])
            if job["role"] == "worker":
                (self.project / "a.py").write_text("value = 2\n")
                for name in ("__pycache__/a.pyc", ".pytest_cache/cache", "build/output"):
                    path = self.project / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("generated")
                report["output_revision"] = worktree.fingerprint(self.project, job["owned_paths"])
            for item in report["evidence"]:
                item.update(passed=True, revision=report.get("output_revision", job["revision"]))
            Path(job["report_path"]).write_text(f"REPORT_JSON_BEGIN\n{json.dumps(report)}\nREPORT_JSON_END\n")
            return {"backend": "app", "identity": job["step_id"], "delivery_status": "sent",
                    "report_path": job["report_path"]}

        (self.project / ".gitignore").write_text("/build/\n")
        (self.project / "a.py").write_text("value = 1\n")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "source")
        for lane, lead_plans in (("complex", False), ("critical", False), ("complex", True), ("critical", True)):
            with self.subTest(lane=lane, lead_plans=lead_plans):
                (self.project / "a.py").write_text("value = 1\n")
                steps = {"planner": {"role": "planner"}}
                if lane == "critical":
                    steps = {"investigator": {"role": "investigator"},
                             "arch": {"role": "arch", "dependencies": ["investigator"]},
                             "planner": {"role": "planner", "dependencies": ["arch"]}}
                if lead_plans:
                    steps = {}
                steps.update(worker={"role": "worker", "owned_paths": ["a.py"],
                                     "dependencies": [] if lead_plans else ["planner"]},
                             reviewer={"role": "reviewer", "dependencies": ["worker"]},
                             verifier={"role": "verifier", "dependencies": ["worker"]})
                task = self.plan(steps, resume=False, task_type="bug" if lane == "critical" else "feature",
                                 scope="multi-module", risk=["migration"] if lane == "critical" else [])
                self.assertEqual(task["lane"], lane)
                task = self.accept(task, "spec")
                self.accept(task, "review", code=2)
                self.accept(task, "verification", code=2)
                if lead_plans:
                    checks = ["dependency_plan"]
                    if lane == "critical":
                        checks.extend(("reproduction", "root_cause", "alternatives_ruled_out",
                                       "regression_check", "investigation", "architecture"))
                    for check in checks:
                        task = self.accept(task, check)
                        self.assertEqual(task["evidence"][-1]["role"], "lead")
                for step in steps:
                    self.fake_dispatch(task, launch=launch)
                    task = self.fake_dispatch(task, collect=step)
                task = self.update(task, "checking", "phase_changed", phase="checking")
                if lane == "critical":
                    task = self.accept(task, "acceptance")
                    self.finish(task, code=3)
                    task = self.accept(task, "rollback")
                else:
                    self.finish(task, code=3)
                source = self.project / "stale.py"
                source.write_text("changed = True\n")
                task = self.accept(task, "acceptance")
                source.unlink()
                self.finish(task, code=3)
                task = self.accept(task, "acceptance")
                task_id = task["task_id"]
                with redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(harness.main(["task", "revision", task_id]), 0)
                revision = stdout.getvalue().strip()
                self.assertRegex(revision, r"^[0-9a-f]{64}$")
                for name in ("__pycache__", ".pytest_cache", "build"):
                    shutil.rmtree(self.project / name)
                self.assertEqual(self.cli("task", "revision", task_id, "--json"), revision)
                source = self.project / "new.py"
                source.write_text("value = 3\n")
                command = ("task", "finish", task_id, "--version", str(task["version"]),
                           "--operation", "finish", "--revision", revision)
                self.cli(*command, code=4)
                self.git("add", "new.py")
                self.cli(*command, code=4)
                self.git("rm", "-f", "new.py")
                count = len(harness.ledger_rows())
                for _ in range(2):
                    self.assertEqual(self.cli(*command)["phase"], "completed")
                self.assertEqual(len(harness.ledger_rows()), count + 1)

    def test_update_missing_retry_cause_reports_shape(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})
        event = self.file("retry.json", {"type": "retry_scheduled", "payload": {"step_id": "a", "attempt_id": "example"}})
        with redirect_stderr(io.StringIO()) as stderr:
            result = harness.main(["task", "update", task["task_id"], "--version", str(task["version"]),
                                   "--operation", "retry", "--file", event])
        self.assertEqual(result, 2)
        self.assertIn("missing", stderr.getvalue())
        self.assertIn('"cause"', stderr.getvalue())
        self.assertIn('"step_id"', stderr.getvalue())

    def test_retry_replaces_missing_terminal(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})
        report_terminal = {"backend": "app", "identity": "gone", "delivery_status": "sent",
                           "live_report": str(self.root / "live.md")}

        def launch(_, job):
            report_terminal["report_path"] = job["report_path"]
            packet = Path(job["packet_path"]).read_text()
            report = packet.split("REPORT_JSON_BEGIN\n", 1)[1].split("\nREPORT_JSON_END", 1)[0]
            Path(job["report_path"]).write_text(f"REPORT_JSON_BEGIN\n{report}\nREPORT_JSON_END\n")
            return report_terminal

        self.fake_dispatch(task, launch=launch)
        task = self.fake_dispatch(task, collect="a")
        task = self.update(task, "retry", "retry_scheduled", step_id="a",
                           attempt_id=task["steps"]["a"]["attempt_id"], cause="implementation")
        with patch.object(herdr_role.DispatchAdapter, "inspect", return_value={
            "status": "failed", "confirmed": True, "cause": "terminal_disconnected",
        }), patch.object(herdr_role.DispatchAdapter, "_run", side_effect=RuntimeError("unknown terminal")), patch.object(
            herdr_role.DispatchAdapter, "launch", return_value={"identity": "new", "delivery_status": "sent"}
        ), patch.object(herdr_role.DispatchAdapter, "select", return_value=None), patch.dict(os.environ, HC_TERMINAL_ID="t1"):
            task = self.cli("dispatch", task["task_id"])
        self.assertEqual(task["steps"]["a"]["state"], "running")
        self.assertEqual(task["steps"]["a"]["terminal"]["identity"], "new")

    def test_s09_lane_escalates_and_records_reason(self):
        task = self.create(task_type="text", scope="local", difficulty="low")
        updated = self.update(task, "risk", "lane_escalated", lane="critical", risk=["permissions"], reason="permission gate")
        self.assertEqual((updated["initial_lane"], updated["lane"]), ("fast", "critical"))
        self.assertEqual(updated["escalations"][0]["reason"], "permission gate")

    def test_s10_critical_rejects_downgrade(self):
        self.cli("task", "create", "--request", self.request, "--acceptance", self.acceptance,
                 "--project", str(self.project), "--facts", self.file("critical.json", {"risk": ["permissions"]}),
                 "--lane", "fast", code=3)

    def test_s11_missing_self_check_blocks_finish(self):
        task = self.plan({}, task_type="text", scope="local", difficulty="low")
        self.finish(self.update(task, "check", "phase_changed", phase="checking"), code=3)

    def test_s12_independent_workers_overlap(self):
        task = self.plan({key: {"role": "worker", "owned_paths": [key]} for key in ("a", "b")})
        barrier = Barrier(2)

        def launch(_, job):
            barrier.wait(timeout=2)
            return {"backend": "app", "identity": job["step_id"], "delivery_status": "sent"}

        result = self.fake_dispatch(task, "--parallel", launch=launch)
        self.assertEqual([result["steps"][key]["state"] for key in ("a", "b")], ["running", "running"])

    def test_s13_overlapping_paths_serialize(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["pkg"]},
                          "b": {"role": "worker", "owned_paths": ["pkg/file"]}})
        result = self.fake_dispatch(task, "--parallel")
        self.assertEqual([result["steps"][key]["state"] for key in ("a", "b")], ["running", "pending"])

    def test_s14_unfinished_dependency_blocks_dispatch(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]},
                          "b": {"role": "reviewer", "dependencies": ["a"]}})
        self.assertEqual(self.fake_dispatch(task, "--parallel")["steps"]["b"]["state"], "pending")

    def test_s15_independent_checks_share_revision(self):
        task = self.plan({"a": {"role": "reviewer"}, "b": {"role": "verifier"}})
        steps = self.fake_dispatch(task, "--parallel")["steps"]
        self.assertEqual(steps["a"]["revision"], steps["b"]["revision"])
        self.assertNotEqual(steps["a"]["terminal"]["identity"], steps["b"]["terminal"]["identity"])

    def test_s16_stale_report_cannot_be_collected(self):
        task = self.plan({"a": {"role": "reviewer"}})

        def launch(_, job):
            fields = ("task_id", "step_id", "attempt_id", "revision", "scope")
            Path(job["report_path"]).write_text(f"REPORT_JSON_BEGIN\n{json.dumps({key: job[key] for key in fields})}\nREPORT_JSON_END")
            return {"backend": "app", "identity": "t2", "report_path": job["report_path"], "delivery_status": "sent"}

        self.fake_dispatch(task, launch=launch)
        (self.project / "changed").write_text("new")
        with patch.dict(os.environ, HC_TERMINAL_ID="t1"):
            self.cli("dispatch", task["task_id"], "--collect", "a", code=4)

    def test_s17_quota_routes_to_eligible_fallback(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}}, task_type="text", scope="local", difficulty="low")
        tracker.save_quota("pi", [{"percent": 1}], path=self.state / "quota.json")
        tracker.save_quota("codex", [{"percent": 0}], path=self.state / "quota.json")

        def launch(_, job):
            self.assertEqual(job["provider"], "codex")
            return {"backend": "app", "identity": "t2", "delivery_status": "sent"}

        with (patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch.object(shutil, "which", return_value="/mock"),
              patch.object(herdr_role.DispatchAdapter, "launch", launch), patch.object(harness, "agy_limits", return_value=[])):
            complete = self.cli("dispatch", task["task_id"], "--no-history")
        self.assertEqual(complete["fallback_count"], 1)
        self.assertEqual(complete["steps"]["a"]["selection"]["excluded"][0]["reason"], "quota")

    def test_s18_uncertain_launch_keeps_ownership(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})

        def launch(_, job):
            raise TimeoutError("uncertain delivery")

        self.assertEqual(self.fake_dispatch(task, launch=launch)["steps"]["a"]["state"], "uncertain")
        def duplicate(_, job):
            raise AssertionError("duplicate")

        self.assertEqual(self.fake_dispatch(task, launch=duplicate)["steps"]["a"]["state"], "uncertain")

    def test_no_terminal_can_be_collected_and_retried(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})

        def no_terminal(_, job):
            return {"backend": "app", "delivery_status": "uncertain", "no_terminal": True}

        task = self.fake_dispatch(task, launch=no_terminal)
        step = task["steps"]["a"]
        self.assertEqual(step["state"], "uncertain")
        task = self.fake_dispatch(task, collect="a")
        self.assertEqual(task["steps"]["a"]["state"], "failed")
        task = self.update(task, "retry", "retry_scheduled", step_id="a",
                           attempt_id=step["attempt_id"], cause="terminal_disconnected")
        retried = self.fake_dispatch(task)["steps"]["a"]
        self.assertEqual(retried["state"], "running")
        self.assertNotEqual(retried["attempt_id"], step["attempt_id"])

    def test_invalid_report_can_be_retried_with_marker_wrapped_report(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})

        def launch(_, job, valid=False):
            report = {key: job[key] for key in ("task_id", "step_id", "attempt_id", "revision", "scope")}
            report["output_revision"] = job["revision"]
            report["evidence"] = [
                {"id": check, "passed": True, "revision": job["revision"], "independent": False,
                 "detail": detail, "output_revision": job["revision"]}
                for check, detail in (("diff_inspected", "git diff a"), ("focused_checks", "exit 0"),
                                      ("acceptance_coverage", "A passed"))
            ]
            wrapped = f"REPORT_JSON_BEGIN\n{json.dumps(report, indent=2)}\nREPORT_JSON_END\n"
            Path(job["report_path"]).write_text(f"## Verdict\nPASS\n\n{wrapped}\n\nDone." if valid else f"## Verdict\n{json.dumps(report)}")
            return {"backend": "app", "identity": "t2", "delivery_status": "sent",
                    "report_path": job["report_path"]}

        task = self.fake_dispatch(task, launch=launch)
        task = self.fake_dispatch(task, collect="a")
        failed = task["steps"]["a"]
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["terminal"]["delivery_status"], "released")
        self.assertTrue(task["failures"][-1]["detail"].startswith("Invalid role report:"))
        task = self.update(task, "retry", "retry_scheduled", step_id="a",
                           attempt_id=failed["attempt_id"], cause="implementation")
        task = self.fake_dispatch(task, launch=lambda adapter, job: launch(adapter, job, valid=True))
        task = self.fake_dispatch(task, collect="a")
        self.assertEqual(task["steps"]["a"]["state"], "completed")
        self.assertNotEqual(task["steps"]["a"]["attempt_id"], failed["attempt_id"])

    def failure(self, task, attempt, cause):
        from task_state import mutate

        if attempt:
            task = mutate(self.state, task["task_id"], task["version"], f"reserve-{attempt}",
                          {"type": "step_reserved", "payload": {"step_id": "a", "attempt_id": attempt, "revision": "rev"}})
        return mutate(self.state, task["task_id"], task["version"], f"fail-{attempt}",
                      {"type": "failure_recorded", "payload": {"step_id": "a", "attempt_id": attempt, "cause": cause}})

    def test_s19_second_failure_needs_reassessment(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})
        task = self.failure(task, "first", "implementation")
        task = self.update(task, "retry", "retry_scheduled", step_id="a", attempt_id="first", cause="implementation")
        task = self.failure(task, "second", "implementation")
        event = self.file("retry.json", {"type": "retry_scheduled", "payload": {
            "step_id": "a", "attempt_id": "second", "cause": "implementation"}})
        self.cli("task", "update", task["task_id"], "--version", str(task["version"]), "--operation", "retry2", "--file", event, code=3)

    def test_s20_permission_failure_never_retries(self):
        task = self.failure(self.plan({"a": {"role": "worker", "owned_paths": ["a"]}}), "first", "permission")
        event = self.file("retry.json", {"type": "retry_scheduled", "payload": {
            "step_id": "a", "attempt_id": "first", "cause": "permission"}})
        self.cli("task", "update", task["task_id"], "--version", str(task["version"]), "--operation", "retry", "--file", event, code=3)

    def test_s21_resume_preserves_partial_work(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})
        task = self.fake_dispatch(task)
        path = self.project / "a"
        path.write_text("partial")
        resumed = self.cli("task", "resume", task["task_id"], "--version", str(task["version"]),
                           "--operation", "resume", "--file", self.file("observations.json", {}))
        self.assertEqual((resumed["phase"], path.read_text()), ("blocked", "partial"))

    def test_s22_replayed_finish_writes_one_row(self):
        task = self.plan({"a": {"role": "planner"}}, deliverable="plan-only")
        task = self.update(task, "check", "phase_changed", phase="checking")

        def launch(_, job):
            fields = ("task_id", "step_id", "attempt_id", "revision", "scope")
            evidence = [{"id": "plan", "passed": True, "revision": job["revision"]}]
            Path(job["report_path"]).write_text(f"REPORT_JSON_BEGIN\n{json.dumps({**{key: job[key] for key in fields}, 'evidence': evidence})}\nREPORT_JSON_END")
            return {"backend": "app", "identity": "t2", "report_path": job["report_path"], "delivery_status": "sent"}

        self.fake_dispatch(task, launch=launch)
        task = self.fake_dispatch(task, collect="a")
        self.assertEqual(self.finish(task)["phase"], "completed")
        self.assertEqual(self.finish(task)["phase"], "completed")
        self.assertEqual(len(harness.ledger_rows()), 1)

    def test_s23_legacy_ledger_is_read_unchanged(self):
        self.state.mkdir()
        sample = next(path for directory in sys.path if directory
                      if (path := Path(directory) / "tests/fixtures/ledger-sample.jsonl").is_file()).read_bytes()
        harness.LEDGER.write_bytes(sample)
        metrics = self.cli("stats", "--last", "50")["overall"]
        self.assertEqual((metrics["tasks"], metrics["fail_rounds"]["positive"],
                          metrics["fail_rounds"]["total"], metrics["findings"]["total"]), (50, 38, 59, 101))
        self.assertEqual(harness.LEDGER.read_bytes(), sample)

    def test_s24_missing_metrics_excluded(self):
        self.state.mkdir()
        harness.LEDGER.write_text('{"worker":"legacy"}\n')
        metrics = self.cli("stats")["overall"]
        self.assertEqual(metrics["first_pass"], {"known": 0, "passed": 0, "rate": None})
        self.assertEqual(metrics["tokens"]["total"], {"known": 0, "median": None})

    def test_s25_task_versions_are_isolated(self):
        left, right = self.create(), self.create()
        self.update(left, "decision", "decision_recorded", note="left")
        self.assertEqual(self.cli("task", "show", right["task_id"])["version"], 1)

    def test_s26_worktree_preserves_uncommitted_changes(self):
        task = self.create()
        file = self.project / "untracked"
        file.write_text("keep")
        self.cli("worktree", "create", task["task_id"], "--project", str(self.project), "--base", "HEAD", code=3)
        self.assertEqual(file.read_text(), "keep")

    def test_s27_legacy_dashboard_and_runs_commands(self):
        self.assertIsInstance(self.cli("runs", "--json"), list)
        self.assertTrue(self.cli("doctor")["modules"]["herdr_role"])

    def test_s28_non_herdr_read_unrestricted_by_lead(self):
        event = {"session_id": "test", "cwd": str(self.project), "tool_name": "Read",
                 "tool_input": {"file_path": str(self.project / "a.py")}}
        with patch.dict(os.environ, HC_TERMINAL_ID="", HERDR_ENV="", HARNESS_ROLE="worker"):
            self.assertIsNone(harness.check_tool(event))

    def test_s29_permission_gate_blocks_credential_reads(self):
        self.prompt()
        path = self.project / ".env"
        path.write_text("test")
        self.assertEqual(self.tool("Read", file_path=str(path), limit=1), "deny")

    def test_cancel_confirms_app_stop_before_releasing_ownership(self):
        task = self.plan({"a": {"role": "worker", "owned_paths": ["same"]}})
        task = self.fake_dispatch(task)
        second = self.plan({"b": {"role": "worker", "owned_paths": ["same"]}})
        with patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch.object(herdr_role.DispatchAdapter, "cancel") as stop:
            result = self.cli("task", "cancel", task["task_id"], "--version", str(task["version"]), "--operation", "cancel")
            stop.assert_called_once_with(task["steps"]["a"]["terminal"])
        self.assertEqual(result["steps"]["a"]["state"], "cancelled")
        self.assertEqual(self.fake_dispatch(second, "--limit", "1")["steps"]["b"]["state"], "running")

    def test_provider_selection_runs_outside_workspace_lock(self):
        import fcntl
        import hashlib

        task = self.plan({"a": {"role": "worker", "owned_paths": ["a"]}})
        identity = hashlib.sha256(str(self.project).encode()).hexdigest()
        lock = self.state / "workspaces" / f"{identity}.lock"
        lock.parent.mkdir(parents=True)

        def select(_, role, step):
            with lock.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return None

        with (patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch.object(herdr_role.DispatchAdapter, "select", select),
              patch.object(herdr_role.DispatchAdapter, "launch",
                           return_value={"backend": "app", "identity": "t2", "delivery_status": "sent"})):
            result = self.cli("dispatch", task["task_id"])
        self.assertEqual(result["steps"]["a"]["state"], "running")
