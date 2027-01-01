import unittest

import policy


class PolicyTests(unittest.TestCase):
    def test_instant(self):
        decision = policy.evaluate({"task_type": "question", "scope": "narrow"})
        self.assertEqual(decision["lane"], "instant")
        self.assertEqual(policy.required_checks(decision), [])
        self.assertTrue(policy.can_finish(decision, {}, "head"))

    def test_fast_requires_complete_self_check(self):
        decision = policy.evaluate({"task_type": "typo", "scope": "local", "difficulty": "low"})
        self.assertEqual(decision["lane"], "fast")
        task = self.evidence(decision)
        self.assertTrue(policy.can_finish(decision, task, "head"))
        task["evidence"] = [item for item in task["evidence"] if item["id"] != "diff_inspected"]
        self.assertFalse(policy.can_finish(decision, task, "head"))

    def test_bug_and_runtime_evidence(self):
        decision = policy.evaluate({"task_type": "bug", "runtime": True})
        self.assertEqual(decision["lane"], "standard")
        task = self.evidence(decision)
        self.assertTrue(policy.can_finish(decision, task, "head"))
        for evidence_id in ("root_cause", "review", "verification", "acceptance_coverage"):
            with self.subTest(evidence_id=evidence_id):
                missing = {"evidence": [e for e in task["evidence"] if e["id"] != evidence_id]}
                self.assertFalse(policy.can_finish(decision, missing, "head"))

    def test_escalates_and_preserves_highest_lane(self):
        fast = policy.evaluate({"task_type": "text", "scope": "local", "difficulty": "low"})
        complex_task = policy.escalate(fast, {"scope": "multi-module"})
        critical = policy.escalate(complex_task, {"risk": ["permissions"]})
        self.assertEqual(complex_task["lane"], "complex")
        self.assertEqual(critical["lane"], "critical")
        self.assertEqual(critical["initial_lane"], "fast")
        self.assertEqual(len(critical["escalations"]), 2)
        self.assertEqual(policy.escalate(critical, {"risk": [], "scope": "local"})["lane"], "critical")

    def test_critical_refuses_stale_failed_and_self_review_evidence(self):
        decision = policy.evaluate({"task_type": "logic", "risk": ["authentication"]})
        task = self.evidence(decision)
        self.assertTrue(policy.can_finish(decision, task, "head"))
        self.assertFalse(policy.can_finish(decision, task, "other"))
        for evidence_id, field, value in (
            ("rollback", "passed", False),
            ("review", "actor", "worker"),
            ("verification", "independent", False),
            ("focused_checks", "passed", False),
        ):
            with self.subTest(evidence_id=evidence_id):
                mutated = [dict(e, **{field: value}) if e["id"] == evidence_id else e for e in task["evidence"]]
                self.assertFalse(policy.can_finish(decision, dict(task, evidence=mutated), "head"))

    def test_explicit_deliverable_stops_at_requested_role(self):
        task = policy.evaluate({"task_type": "bug", "deliverable": "plan-only"})
        self.assertEqual(policy.required_checks(task), [{"id": "plan", "role": "planner", "independent": False}])
        self.assertTrue(policy.can_finish(task, self.evidence(task), "head"))

    @staticmethod
    def evidence(decision):
        return {
            "implementation_actors": ["worker"],
            "evidence": [
                dict(check, actor=check["role"], passed=True, revision="head")
                for check in policy.required_checks(decision)
            ],
        }


class RiskVocabularyTests(unittest.TestCase):
    def test_synonyms_are_critical_and_unknown_words_fail(self):
        for value in ("auth", "payment", "credentials", "secrets", "permissions"):
            with self.subTest(value=value):
                self.assertEqual(policy.evaluate({"risk": [value]})["lane"], "critical")
        with self.assertRaisesRegex(ValueError, "unknown risk"):
            policy.evaluate({"risk": ["contrived"]})


class RiskDiagnosticTests(unittest.TestCase):
    def test_unknown_risk_lists_accepted_words(self):
        import policy

        with self.assertRaisesRegex(ValueError, "unknown risk: high") as error:
            policy.normalize_risk(["high"])
        for word in policy.CRITICAL_RISKS | policy.RISK_ALIASES.keys():
            self.assertIn(word, str(error.exception))
