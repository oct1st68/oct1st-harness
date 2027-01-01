import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import stats
import tracker


def sample_rows():
    root = Path(os.environ.get("FLOW_TEST_ROOT", Path(__file__).resolve().parents[2]))
    path = root / "tests/fixtures/ledger-sample.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def row(**extra):
    return {"worker": "flash", "verdict": "pass", **extra}


class Legacy(unittest.TestCase):
    def test_legacy_sample_totals_are_not_rewritten(self):
        rows = sample_rows()
        result = stats.aggregate(rows)
        self.assertEqual(result["rows"], 50)
        self.assertEqual(result["overall"]["tasks"], 50)
        self.assertEqual(result["overall"]["fail_rounds"]["total"], 59)
        self.assertEqual(result["overall"]["fail_rounds"]["positive"], 38)
        self.assertEqual(result["overall"]["findings"]["total"], 101)
        self.assertEqual(result["overall"]["first_pass"], {"known": 0, "passed": 0, "rate": None})
        self.assertEqual(result["policy_version"], stats.POLICY_VERSION)

    def test_unknown_values_leave_the_denominator(self):
        rows = [row(), row(fail_rounds=None, findings="x", wall_time=None, total_tokens=None),
                row(fail_rounds="2", findings="", wall_time=None, total_tokens="1200")]
        result = stats.aggregate(rows)
        self.assertEqual(result["overall"]["fail_rounds"], {"known": 1, "total": 2, "positive": 1,
                                                            "mean": 2.0, "median": 2.0})
        self.assertEqual(result["overall"]["tokens"]["total"], {"known": 1, "median": 1200.0})
        self.assertEqual(result["overall"]["tokens"]["lead"], {"known": 0, "median": None})
        self.assertEqual(result["overall"]["wall_time"], {"known": 0, "mean": None, "median": None})
        self.assertIsNone(result["overall"]["first_pass"]["rate"])


class Grouping(unittest.TestCase):
    def test_lane_groups_follow_the_tier_mapping(self):
        rows = [row(tier="small"), row(tier="normal"), row(tier="risky"), row(), row(lane="fast"),
                row(final_lane="critical", lane="fast")]
        result = stats.aggregate(rows, group_by="lane")
        self.assertEqual(result["group_by"], "lane")
        self.assertEqual({key: value["tasks"] for key, value in result["groups"].items()},
                         {"critical": 2, "fast": 2, "standard": 1, "unknown": 1})
        self.assertEqual(result["overall"]["tasks"], 6)

    def test_model_and_provider_groups(self):
        rows = [row(worker_model="gpt-6.2-sol", provider="codex"), row(worker="flash", provider="pi"),
                row(worker_model="gpt-6.2-sol", provider="codex")]
        models = stats.aggregate(rows, group_by="model")["groups"]
        self.assertEqual({key: value["tasks"] for key, value in models.items()},
                         {"flash": 1, "gpt-6.2-sol": 2})
        providers = stats.aggregate(rows, group_by="provider")["groups"]
        self.assertEqual(sorted(providers), ["codex", "pi"])

    def test_invalid_group_by_is_rejected(self):
        with self.assertRaises(ValueError):
            stats.aggregate([row()], group_by="nonsense")


class Metrics(unittest.TestCase):
    def test_median_and_mean_wall_time(self):
        rows = [row(wall_time="10"), row(wall_time=20), row(wall_seconds=60)]
        result = stats.aggregate(rows)["overall"]["wall_time"]
        self.assertEqual(result, {"known": 3, "mean": 30.0, "median": 20.0})

    def test_causes_are_separated_and_none_is_dropped(self):
        rows = [row(failure_reason="specification"), row(failure_cause="quota"),
                row(failure_reason="specification"), row(failure_reason="none"), row()]
        result = stats.aggregate(rows)["overall"]["causes"]
        self.assertEqual(result, {"quota": 1, "specification": 2})
        self.assertEqual(stats.aggregate(rows, group_by="cause")["groups"]["specification"]["tasks"], 2)

    def test_flags_verified_fallback_and_reopen(self):
        rows = [row(first_pass="true", fallback_count="1", reopened=True, verification_level="verified"),
                row(first_pass="false", fallback_count="0", verification_level="static"),
                row(first_pass=None, label="Verified"), row()]
        result = stats.aggregate(rows)["overall"]
        self.assertEqual(result["first_pass"], {"known": 2, "passed": 1, "rate": 0.5})
        self.assertEqual(result["fallback"], {"known": 2, "tasks": 1, "rate": 0.5})
        self.assertEqual(result["reopened"], {"count": 1, "rate": 0.25})
        self.assertEqual(result["verified"], {"known": 3, "verified": 2, "rate": 0.667})
        self.assertEqual(result["verdicts"], {"pass": 4, "fail": 0, "unknown": 0})

    def test_active_and_blocked_are_counted_from_phase(self):
        rows = [row(phase="implementing"), row(phase="blocked"), row(phase="completed")]
        result = stats.aggregate(rows)["overall"]
        self.assertEqual((result["active"], result["blocked"]), (1, 1))


class Suggestions(unittest.TestCase):
    def test_below_the_sample_threshold_nothing_is_suggested(self):
        rows = [row(worker_model="flash", first_pass="false", reopened=True) for _ in range(5)]
        self.assertEqual(stats.suggest(rows), [])

    def test_low_first_pass_needs_twenty_measured_outcomes(self):
        rows = [row(worker_model="flash", first_pass="false") for _ in range(20)]
        found = {s["kind"]: s for s in stats.suggest(rows)}
        self.assertIn("low_first_pass", found)
        entry = found["low_first_pass"]
        self.assertEqual((entry["subject"], entry["samples"], entry["threshold"]), ("flash", 20, 20))
        self.assertTrue(entry["association"])

    def test_reopen_and_verification_gaps(self):
        rows = [row(worker_model="gpt", reopened=True, verification_level="static", first_pass="true")
                for _ in range(24)]
        kinds = {s["kind"] for s in stats.suggest(rows)}
        self.assertIn("reopen_rate", kinds)
        self.assertIn("verification_gap", kinds)

    def test_cause_concentration_and_provider_timeouts(self):
        timeouts = [row(provider="agy", failure_reason="timeout", verdict="fail") for _ in range(24)]
        self.assertIn("provider_timeouts", {s["kind"] for s in stats.suggest(timeouts)})
        spec = [row(provider="codex", failure_reason="specification", verdict="fail") for _ in range(24)]
        self.assertIn("cause_share", {s["kind"] for s in stats.suggest(spec)})


class TrackerState(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        self.root = Path(tempfile.mkdtemp())
        mock.patch.object(tracker, "RUNS", self.root / "runs").start()

    def test_failures_are_scoped_to_a_workspace(self):
        tracker.record_failure("pi", "flash", workspace_id="workspace-a")
        self.assertTrue(tracker.recently_failed("pi", "flash", workspace_id="workspace-a"))
        self.assertFalse(tracker.recently_failed("pi", "flash", workspace_id="workspace-b"))

    def test_three_consecutive_failures_stall_the_engine(self):
        clock = iter(range(1000, 2000))
        with mock.patch.object(tracker.time, "time", side_effect=lambda: next(clock)):
            for expected in (0, 1, 2):
                self.assertEqual(tracker.failure_streak("pi"), expected)
                self.assertFalse(tracker.stalled("pi"))
                tracker.record_failure("pi", "")
            self.assertEqual(tracker.failure_streak("pi"), 3)
            self.assertTrue(tracker.stalled("pi"))
            self.assertTrue(tracker.recently_failed("pi"))

    def test_a_success_resets_the_streak(self):
        for _ in range(4):
            tracker.record_failure("pi", "")
        self.assertTrue(tracker.stalled("pi"))
        tracker.save({"id": "pi-done", "engine": "flash", "model": "", "start": 1,
                      "end": tracker.time.time(), "ok": True})
        self.assertEqual(tracker.failure_streak("pi"), 0)
        self.assertFalse(tracker.stalled("pi"))
        self.assertFalse(tracker.recently_failed("pi"))

    def test_shared_quota_state_survives_concurrent_writers(self):
        path = self.root / "quota.json"
        errors = []

        def write(index):
            try:
                tracker.save_quota(f"provider-{index}", [{"label": "5h", "percent": index / 100}], path)
            except Exception as error:  # surfaced below, not swallowed
                errors.append(error)

        threads = [threading.Thread(target=write, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        data = tracker.load_quota(path=path)
        self.assertEqual(sorted(data), [f"provider-{index}" for index in range(8)])
        self.assertEqual(tracker.load_quota("provider-3", path=path)["limits"], [{"label": "5h", "percent": 0.03}])
        self.assertIsNone(tracker.load_quota("missing", path=path))
        self.assertEqual(list(self.root.glob("quota.json.*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
