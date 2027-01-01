import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dash
import harness as h
import tracker


def row(**extra):
    return {"date": "2026-12-30 10:00", "worker": "flash", "reviewer": "agy", "tier": "normal",
            "verdict": "pass", "findings": "1", "fail_rounds": "1", "label": "Verified", "note": "", **extra}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        self.root = Path(tempfile.mkdtemp())
        mock.patch.object(h, "STATE", self.root).start()
        mock.patch.object(h, "LEDGER", self.root / "ledger.jsonl").start()
        mock.patch.object(h, "SESSIONS", self.root / "sessions").start()
        mock.patch.object(h, "OVERNIGHT", self.root / "overnight.json").start()
        mock.patch.object(tracker, "RUNS", self.root / "runs").start()
        mock.patch.dict(dash.slow, {"quota": None, "docker": [], "engines": {}, "quota_at": None}, clear=True)

    def write_rows(self, rows):
        h.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        h.LEDGER.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def write_task(self, task_id, **fields):
        folder = h.STATE / "tasks" / task_id
        folder.mkdir(parents=True, exist_ok=True)
        record = {"schema": 1, "task_id": task_id, "version": 1, "phase": "created", "lane": "standard",
                  "owner": "lead", "workspace": {"revision": "abc123def"}, **fields}
        (folder / "task.json").write_text(json.dumps(record))
        return folder


class Snapshot(Fixture):
    def test_measured_outcomes_reach_the_page_data(self):
        self.write_rows([row(first_pass="true", wall_time="120", fallback_count="0", reopened=False,
                             verification_level="verified", task_type="bug", initial_lane="standard",
                             final_lane="standard", failure_reason="none"),
                         row(worker="gpt-6.2-sol", provider="codex", tier="risky", first_pass="false",
                             wall_time=None, total_tokens=None, failure_reason="implementation")])
        data = dash.snapshot()
        overall = data["metrics"]["overall"]
        self.assertEqual(overall["tasks"], 2)
        self.assertEqual(overall["first_pass"], {"known": 2, "passed": 1, "rate": 0.5})
        self.assertEqual(overall["causes"], {"implementation": 1})
        self.assertEqual(sorted(data["metrics"]["by_lane"]), ["critical", "standard"])
        self.assertEqual(sorted(data["metrics"]["by_model"]), ["flash", "gpt-6.2-sol"])
        self.assertEqual(data["metrics"]["policy_version"], "stats-1")
        self.assertEqual(data["ledger"][0]["worker"], "gpt-6.2-sol")
        self.assertEqual(data["workers"]["flash"]["tasks"], 1)
        self.assertEqual(json.loads(json.dumps(data))["app"], "harness")

    def test_running_and_blocked_tasks_are_listed(self):
        self.write_task("flow-a", phase="implementing", lane="complex")
        self.write_task("flow-b", phase="blocked", lane="critical")
        self.write_task("flow-c", phase="completed")
        (h.STATE / "tasks" / "broken").mkdir(parents=True)
        (h.STATE / "tasks" / "broken" / "task.json").write_text("{not json")
        data = dash.snapshot()
        listed = {task["id"]: task for task in data["tasks"]}
        self.assertEqual(sorted(listed), ["flow-a", "flow-b", "flow-c"])
        self.assertTrue(listed["flow-a"]["active"])
        self.assertTrue(listed["flow-b"]["blocked"])
        self.assertFalse(listed["flow-c"]["active"])
        self.assertEqual(listed["flow-a"]["revision"], "abc123def")

    def test_missing_values_stay_null_and_serialisable(self):
        self.write_rows([row(total_tokens=None, lead_tokens=None, wall_time=None, first_pass=None,
                             verification_level=None, label=None, fail_rounds=None, findings=None)])
        data = dash.snapshot()
        overall = data["metrics"]["overall"]
        self.assertIsNone(overall["first_pass"]["rate"])
        self.assertIsNone(overall["tokens"]["total"]["median"])
        self.assertIsNone(overall["verified"]["rate"])
        self.assertIsNone(overall["wall_time"]["median"])
        self.assertEqual(data["tasks"], [])
        json.dumps(data, ensure_ascii=False)

    def test_empty_state_is_safe(self):
        data = dash.snapshot()
        self.assertEqual((data["ledger"], data["tasks"], data["runs"]), ([], [], []))
        self.assertEqual(data["metrics"]["overall"]["tasks"], 0)
        self.assertEqual(data["metrics"]["suggestions"], [])

    def test_suggestions_need_enough_samples(self):
        self.write_rows([row(first_pass="false", reopened=True) for _ in range(5)])
        self.assertEqual(dash.snapshot()["metrics"]["suggestions"], [])
        self.write_rows([row(worker="flash", first_pass="false", reopened=True,
                             verification_level="static") for _ in range(24)])
        kinds = {s["kind"] for s in dash.snapshot()["metrics"]["suggestions"]}
        self.assertIn("low_first_pass", kinds)
        self.assertIn("reopen_rate", kinds)

    def test_missing_quota_does_not_break_the_page_data(self):
        midnight = dict(dash.slow)["quota"]
        self.assertIsNone(midnight)
        data = dash.snapshot()
        self.assertIsNone(data["quota"])
        json.dumps(data)


class Page(unittest.TestCase):
    def test_page_renders_new_sections_without_innerhtml(self):
        page = dash.PAGE.read_text()
        self.assertNotIn("innerHTML", page)
        for element in ("measure-tiles", "lanes", "models", "causes", "tasks", "suggestions"):
            self.assertIn(f'id="{element}"', page)
            self.assertIn(f"fill('{element}'", page)
        self.assertIn("drawMetrics", page)
        self.assertIn("function draw(d)", page)


if __name__ == "__main__":
    unittest.main()
