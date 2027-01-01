from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import task_state


class RecoveryTests(unittest.TestCase):
    def test_permission_and_retry_budget(self):
        task = {"steps": {"one": {"operational_retries": 2}}, "failures": []}
        self.assertFalse(task_state.retry_decision(task, "one", "permission")["retry"])
        self.assertFalse(task_state.retry_decision(task, "one", "timeout")["retry"])
        task["failures"] = [
            {"step_id": "one", "attempt_id": attempt, "cause": "implementation"}
            for attempt in ("a", "b")
        ]
        self.assertTrue(task_state.retry_decision(task, "one", "implementation")["reassess"])

    def test_retain_live_terminal_and_invalidate_stale_evidence(self):
        with TemporaryDirectory() as directory:
            task = task_state.create(Path(directory), {"workspace": {"revision": "old"}})
        task["phase"] = "checking"
        task["steps"] = {
            "worker": {"role": "worker", "state": "running", "revision": "old", "terminal": {"identity": "a"}},
            "check": {"role": "reviewer", "state": "completed", "revision": "old", "evidence": [{"passed": True}]},
        }
        before = deepcopy(task)
        result = task_state.reconcile(task, {"revision": "new", "terminals": {"worker": {"status": "running"}}})
        self.assertEqual(result["steps"]["worker"]["state"], "running")
        self.assertEqual(result["steps"]["check"]["state"], "pending")
        self.assertEqual(task, before)

    def test_finish_recovers_after_ledger_append(self):
        import json
        from unittest.mock import patch

        with TemporaryDirectory() as directory:
            state = Path(directory)
            task = task_state.create(state, {"task_type": "question", "scope": "narrow", "lane": "instant"})
            task_id = task["task_id"]
            for phase in ("ready", "checking"):
                task = task_state.mutate(state, task_id, task["version"], phase,
                                         {"type": "phase_changed", "payload": {"phase": phase}})
            ledger = state / "ledger.jsonl"
            with patch.object(task_state, "write_task", wraps=task_state.write_task) as write:
                def interrupt(path, record):
                    if record["phase"] == "completed":
                        raise OSError("simulated crash")
                    return task_state.atomic_write(path / "task.json", json.dumps(record))

                write.side_effect = interrupt
                with self.assertRaises(OSError):
                    task_state.finish(state, task_id, task["version"], "finish", "rev", ledger=ledger)
            pending = task_state.load(state, task_id)
            self.assertEqual(pending["phase"], "finish_pending")
            completed = task_state.resume(state, task_id, pending["version"], "resume", {})
            self.assertEqual(completed["phase"], "completed")
            task_state.finish(state, task_id, task["version"], "finish", "rev", ledger=ledger)
            self.assertEqual([json.loads(line)["task_id"] for line in ledger.read_text().splitlines()], [task_id])
