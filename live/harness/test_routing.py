import unittest

import routing

COHORT = {"role": "worker", "task_type": "bug", "difficulty": "medium", "risk": ["security"]}


def candidate(provider, model="", **extra):
    return {"provider": provider, "model": model or f"{provider}-model", **extra}


def request(**extra):
    return {**COHORT, **extra}


def history(model, samples=25, first_pass=True, rounds="0", wall=100, **extra):
    return [{**COHORT, "worker_model": model, "first_pass": "true" if first_pass else "false",
             "fail_rounds": rounds, "wall_time": wall, **extra} for _ in range(samples)]


class Quota(unittest.TestCase):
    def test_exhausted_quota_selects_next_eligible_provider(self):
        result = routing.select(request(quota={"pi": 95}), [candidate("pi", "flash"), candidate("codex", "gpt"),
                                                            candidate("agy", "helium")], [])
        self.assertEqual((result["provider"], result["model"]), ("codex", "gpt"))
        self.assertTrue(result["fallback"])
        self.assertEqual([(e["provider"], e["reason"]) for e in result["excluded"]], [("pi", "quota")])
        self.assertIn("fallback", result["reason"])
        self.assertEqual(result["policy_version"], routing.POLICY_VERSION)

    def test_quota_fallback_keeps_capability_restrictions(self):
        candidates = [candidate("pi", "flash"), candidate("codex", "gpt", reasoning=True)]
        needs = request(needs={"reasoning": True}, quota={"codex": 100})
        result = routing.select(needs, candidates, [])
        self.assertIsNone(result["provider"])
        self.assertEqual(sorted(e["reason"] for e in result["excluded"]), ["needs reasoning", "quota"])
        self.assertIn("no eligible provider", result["reason"])

        chosen = routing.select(request(needs={"reasoning": True}), candidates, [])
        self.assertEqual(chosen["provider"], "codex")

    def test_unknown_quota_counts_as_available(self):
        result = routing.select(request(quota={"pi": None}), [candidate("pi", "flash")], [])
        self.assertEqual(result["provider"], "pi")
        self.assertFalse(result["fallback"])

    def test_unavailable_and_threshold(self):
        result = routing.select(request(unavailable=["agy"], threshold=50, quota={"pi": 60}),
                                [candidate("pi"), candidate("agy"), candidate("codex")], [])
        self.assertEqual(result["provider"], "codex")
        self.assertEqual({e["reason"] for e in result["excluded"]}, {"quota", "unavailable"})


class Capability(unittest.TestCase):
    def test_role_task_type_and_difficulty(self):
        candidates = [candidate("agy", roles=["reviewer"]),
                      candidate("pi", task_types=["docs"]),
                      candidate("codex", max_difficulty="low"),
                      candidate("claude", reasoning=True)]
        result = routing.select(request(), candidates, [])
        self.assertEqual(result["provider"], "claude")
        self.assertEqual([(e["provider"], e["reason"]) for e in result["excluded"]],
                         [("agy", "role"), ("pi", "task_type"), ("codex", "difficulty")])

    def test_reviewer_independence(self):
        result = routing.select(request(role="reviewer", author="codex", independent=True),
                                [candidate("codex", "gpt", independent=True), candidate("agy", "helium"),
                                 candidate("claude", "opus", independent=False)], [])
        self.assertEqual(result["provider"], "agy")
        self.assertEqual([(e["provider"], e["reason"]) for e in result["excluded"]],
                         [("codex", "not independent"), ("claude", "not independent")])

    def test_no_candidates(self):
        result = routing.select(request(), [], [])
        self.assertEqual((result["provider"], result["model"], result["eligible"]), (None, None, []))
        self.assertFalse(result["fallback"])


class History(unittest.TestCase):
    def candidates(self):
        return [candidate("codex", "gpt"), candidate("pi", "flash")]

    def test_thin_history_keeps_default_order(self):
        result = routing.select(request(), self.candidates(),
                                history("flash", samples=19) + history("gpt", samples=19, first_pass=False))
        self.assertEqual(result["model"], "gpt")
        self.assertFalse(result["history"]["used"])
        self.assertIn("insufficient measured history", result["reason"])
        self.assertEqual(result["history"]["threshold"], routing.MIN_SAMPLES)

    def test_enough_history_reorders_eligible_candidates(self):
        rows = history("gpt", samples=20, first_pass=False, rounds="2") + history("flash", samples=20)
        result = routing.select(request(), self.candidates(), rows)
        self.assertEqual(result["model"], "flash")
        self.assertTrue(result["history"]["used"])
        self.assertEqual(result["history"]["samples"]["flash"]["samples"], 20)
        self.assertEqual(result["history"]["samples"]["flash"]["first_pass"], 1.0)
        self.assertEqual(result["history"]["cohort"]["risk"], ("security",))

    def test_history_outside_the_cohort_is_ignored(self):
        rows = history("flash", samples=30, difficulty="high")
        result = routing.select(request(), self.candidates(), rows)
        self.assertEqual(result["model"], "gpt")
        self.assertFalse(result["history"]["used"])
        self.assertEqual(result["history"]["samples"], {})

    def test_no_history_rollback(self):
        rows = history("gpt", samples=20, first_pass=False) + history("flash", samples=20)
        result = routing.select(request(), self.candidates(), rows, use_history=False)
        self.assertEqual(result["model"], "gpt")
        self.assertFalse(result["history"]["used"])


class RepeatedFailure(unittest.TestCase):
    def test_second_same_cause_failure_moves_the_model_back(self):
        retry = {"model": "gpt", "cause": "implementation", "count": 2}
        result = routing.select(request(retry=retry), [candidate("codex", "gpt"), candidate("pi", "flash")], [])
        self.assertEqual(result["model"], "flash")
        self.assertTrue(result["reassessment"])
        self.assertEqual([e["model"] for e in result["deferred"]], ["gpt"])
        self.assertIn("reassessment", result["reason"])

    def test_only_candidate_is_not_dropped(self):
        retry = {"model": "gpt", "cause": "implementation", "count": 2}
        result = routing.select(request(retry=retry), [candidate("codex", "gpt")], [])
        self.assertEqual(result["model"], "gpt")
        self.assertFalse(result["reassessment"])
        self.assertEqual(result["deferred"], [])

    def test_one_failure_changes_nothing(self):
        retry = {"model": "gpt", "cause": "implementation", "count": 1}
        result = routing.select(request(retry=retry), [candidate("codex", "gpt"), candidate("pi", "flash")], [])
        self.assertEqual(result["model"], "gpt")
        self.assertFalse(result["reassessment"])


if __name__ == "__main__":
    unittest.main()
