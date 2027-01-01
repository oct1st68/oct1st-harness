import json
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

import dispatch
import task_state


class DispatchTests(unittest.TestCase):
    def test_parse_report_wrappers(self):
        body = '{"task_id": "flow-test"}'
        marked = f"REPORT_JSON_BEGIN\n{body}\nREPORT_JSON_END"
        fenced = f"```json\n{body}\n```"
        expected = {"task_id": "flow-test"}
        for report in (body, fenced):
            self.assertEqual(dispatch.parse_report(report.encode()), expected)
        for report in (marked, f"```\n{marked}\n```",
                       f"REPORT_JSON_BEGIN\n{fenced}\nREPORT_JSON_END",
                       f"## Verdict\nPASS\n\n{marked}\n\nDone."):
            with self.subTest(report=report):
                self.assertEqual(dispatch.parse_report(report.encode(), require_markers=True), expected)
        for report in (body, fenced, f"## Verdict\n{body}", "## Verdict\nPASS",
                       f"{marked}\n{marked}", f"REPORT_JSON_BEGIN\n{marked}",
                       f"{marked}\nREPORT_JSON_END",
                       f"REPORT_JSON_BEGIN\n{fenced}\nDone.\nREPORT_JSON_END"):
            with self.subTest(report=report), self.assertRaises(ValueError):
                dispatch.parse_report(report.encode(), require_markers=True)

    def test_packet_scales_guidance_by_provider(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "request.md").write_text("Change the fixture")
            task = {"lane": "complex", "task_type": "feature", "task_id": "flow-test",
                    "request": "request.md", "acceptance": [{"id": "A", "check": "fixture passes"}]}
            for provider in ("codex", "claude", "pi", "copilot", "agy"):
                with self.subTest(provider=provider):
                    step = {"role": "worker", "owned_paths": ["fixture.py"], "provider": provider}
                    job = dispatch._job(root, root, task, "worker", step, provider, "rev")
                    packet = Path(job["packet_path"]).read_text()
                    self.assertIn("NO COMMENTS", packet)
                    self.assertIn("even if your role has its own report format", packet)
                    self.assertIn("fixture passes", packet)
                    checklist = provider in {"pi", "copilot", "agy"}
                    self.assertEqual("1. Confirm" in packet, checklist)
                    self.assertEqual("Set your own command timeouts" in packet, not checklist)
                    self.assertEqual("manage your own context" in packet, not checklist)
                    self.assertEqual('"packet_path"' in packet, checklist)

    def test_worker_fingerprint_command_uses_installed_harness(self):
        with TemporaryDirectory(prefix="flow worker's repo ") as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                            "commit", "--allow-empty", "-qm", "initial"], cwd=root, check=True)
            (root / "request.md").write_text("Change the fixture")
            (root / "fixture file.py").write_text("changed")
            task = {"lane": "complex", "task_type": "feature", "task_id": "flow-test",
                    "request": "request.md", "acceptance": []}
            step = {"role": "worker", "owned_paths": ["fixture file.py"], "provider": "codex"}
            job = dispatch._job(root, root, task, "worker", step, "attempt", "rev")
            packet = Path(job["packet_path"]).read_text()
            command = next(line for line in packet.splitlines() if line.startswith("python3 -c "))
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            revision = subprocess.check_output(shlex.split(command), cwd=root, env=env, text=True)
            self.assertEqual(revision.strip(), dispatch.fingerprint(root, step["owned_paths"]))

    def test_rejects_duplicate_unknown_and_cyclic_steps(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for steps in (
                [{"id": "a"}, {"id": "a"}],
                {"a": {"dependencies": ["b"]}},
                {"a": {"dependencies": ["b"]}, "b": {"dependencies": ["a"]}},
                {"a": {"role": "worker", "owned_paths": ["../escape"]}},
            ):
                with self.subTest(steps=steps), self.assertRaises(ValueError):
                    dispatch.validate_plan({"steps": steps}, root)

    def test_parallel_launch_and_collect(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            state, project = root / "state", root / "project"
            project.mkdir()
            subprocess.run(["git", "init", "-q", str(project)], check=True)
            subprocess.run(["git", "-C", str(project), "-c", "user.name=Test", "-c",
                            "user.email=test@example.com", "commit", "--allow-empty", "-qm", "initial"], check=True)
            task = task_state.create(state, {"workspace": {"project": str(project)}})
            task_id = task["task_id"]
            task = task_state.mutate(state, task_id, 1, "plan", {"type": "plan_set", "payload": {"steps": {
                "a": {"role": "worker", "owned_paths": ["a"]},
                "b": {"role": "worker", "owned_paths": ["b"]},
                "c": {"role": "reviewer", "dependencies": ["a", "b"]},
            }}})
            task_state.mutate(state, task_id, task["version"], "ready",
                              {"type": "phase_changed", "payload": {"phase": "ready"}})
            barrier = Barrier(2)

            class Adapter:
                def launch(self, job):
                    barrier.wait(timeout=3)
                    if len(job["name"]) > 32:
                        raise ValueError("invalid terminal name")
                    report = json.dumps({
                        key: job[key] for key in ("task_id", "step_id", "attempt_id", "revision", "scope")
                    })
                    Path(job["report_path"]).write_text(f"REPORT_JSON_BEGIN\n{report}\nREPORT_JSON_END")
                    return {"backend": "fake", "identity": job["name"], "delivery_status": "sent"}

                def inspect(self, terminal):
                    return {"status": "complete"}

            adapter = Adapter()
            launched = dispatch.dispatch(state, task_id, adapter, parallel=True)
            self.assertEqual(launched["steps"]["a"]["state"], "running")
            self.assertEqual(launched["steps"]["b"]["state"], "running")
            names = {launched["steps"][step]["terminal"]["identity"] for step in ("a", "b")}
            self.assertEqual(len(names), 2)
            for name in names:
                self.assertRegex(name, r"^[a-z0-9][a-z0-9_.-]{0,31}$")
                self.assertNotRegex(name, r"^t[0-9]+$")
            self.assertEqual(launched["steps"]["c"]["state"], "pending")
            collected = dispatch.collect(state, task_id, "a", adapter)
            self.assertEqual(collected["steps"]["a"]["state"], "completed")
