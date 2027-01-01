from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import task_state


class TaskStateTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.task = task_state.create(self.state, {"request": "Change", "lane": "fast"})
        self.task_id = self.task["task_id"]

    def test_mutation_is_idempotent_and_checks_version(self):
        event = {"type": "phase_changed", "payload": {"phase": "ready"}}
        updated = task_state.mutate(self.state, self.task_id, 1, "ready", event)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(task_state.mutate(self.state, self.task_id, 1, "ready", event), updated)
        with self.assertRaises(task_state.Conflict):
            task_state.mutate(self.state, self.task_id, 1, "new", event)

    def test_reopen_creates_linked_record(self):
        previous = task_state.mutate(self.state, self.task_id, 1, "cancel", {"type": "cancelled"})
        reopened = task_state.mutate(self.state, self.task_id, previous["version"], "reopen", {"type": "reopened"})
        self.assertNotEqual(reopened["task_id"], self.task_id)
        self.assertEqual(reopened["reopened"], self.task_id)
        self.assertEqual(task_state.load(self.state, self.task_id)["phase"], "cancelled")

    def test_abandon_releases_reservation_without_terminal(self):
        for status in ("reserved", "uncertain"):
            with self.subTest(status=status):
                task = task_state.create(self.state, {"request": "Change", "lane": "fast"})
                events = [
                    ("plan_set", {"steps": {"work": {"role": "worker"}}}),
                    ("step_reserved", {"step_id": "work", "attempt_id": "attempt", "revision": "rev"}),
                ]
                if status == "uncertain":
                    events.append(("step_launched", {"step_id": "work", "attempt_id": "attempt",
                                                     "state": "uncertain", "terminal": None}))
                events.append(("step_abandoned", {"step_id": "work"}))
                for kind, payload in events:
                    task = task_state.mutate(self.state, task["task_id"], task["version"], kind,
                                             {"type": kind, "payload": payload})
                self.assertEqual(task["steps"]["work"]["state"], "failed")
                self.assertIsNone(task["steps"]["work"]["terminal"])

    def test_rejects_escaping_paths_and_invalid_phases(self):
        with self.assertRaises(ValueError):
            task_state.load(self.state, "../task")
        with self.assertRaises(ValueError):
            task_state.mutate(self.state, self.task_id, 1, "skip", {"type": "phase_changed", "payload": {"phase": "completed"}})
        with self.assertRaises(ValueError):
            task_state.mutate(self.state, self.task_id, 1, "escape", {"type": "artifact_registered", "payload": {"path": "../task"}})
