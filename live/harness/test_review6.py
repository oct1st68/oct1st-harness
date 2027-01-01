import unittest

import policy
import test_fix_round

SCOPES = ("narrow", "local", "multi-module", "public-interface", "multiple-workers", "architectural")


class RoleOnlyShortcutTests(unittest.TestCase):
    cli = test_fix_round.WorkflowRepairTests.cli
    setUp = test_fix_round.WorkflowRepairTests.setUp
    file = test_fix_round.WorkflowRepairTests.file
    command = test_fix_round.WorkflowRepairTests.command
    create = test_fix_round.WorkflowRepairTests.create
    update = test_fix_round.WorkflowRepairTests.update
    plan = test_fix_round.WorkflowRepairTests.plan
    accept = test_fix_round.WorkflowRepairTests.accept

    def finish(self, task, code):
        revision = self.command("task", "revision", task["task_id"], "--json")
        return self.command("task", "finish", task["task_id"], "--version", str(task["version"]),
                            "--operation", "finish", "--revision", revision, code=code)

    def journey(self, deliverable, check, roles, edit, code, accept_code=0):
        task = self.create(resume=False, task_type="feature", scope="multi-module",
                           risk=["migration"], deliverable=deliverable)
        task = self.plan(task, roles)
        if check:
            if accept_code:
                self.command("task", "accept", task["task_id"], "--check", check, "--detail",
                             f"Observed {check} for the fixture", "--version", str(task["version"]),
                             "--operation", check, code=accept_code)
            else:
                task = self.accept(task, check)
        if edit:
            (self.project / "a.py").write_text(f"changed = {deliverable!r}\n")
        task = self.update(task, "phase_changed", {"phase": "checking"})
        return self.finish(task, code)

    def test_changed_source_blocks_critical_plan_only(self):
        self.journey("plan-only", "plan", [("implement", "worker")], True, 3, accept_code=2)

    def test_changed_source_blocks_critical_plan_only_without_worker_step(self):
        self.journey("plan-only", "plan", [("planning", "planner")], True, 3)

    def test_worker_step_disables_shortcut(self):
        self.journey("plan-only", "plan", [("implement", "worker")], False, 3, accept_code=2)

    def test_unchanged_plan_only_still_finishes(self):
        self.journey("plan-only", "plan", [("planning", "planner")], False, 0)

    def test_changed_source_blocks_critical_for_every_deliverable(self):
        for deliverable, check, roles in (
            ("plan-only", "plan", [("planning", "planner")]),
            ("review-only", None, [("review", "reviewer")]),
            ("research-only", None, [("research", "researcher")]),
            ("verify-only", None, [("verify", "verifier")]),
            ("verification-only", None, [("verify", "verifier")]),
        ):
            with self.subTest(deliverable=deliverable):
                task = self.create(resume=False, task_type="feature", scope="multi-module",
                                   risk=["migration"], deliverable=deliverable)
                task = self.plan(task, roles)
                if check:
                    task = self.accept(task, check)
                (self.project / "a.py").write_text(f"changed = {deliverable!r}\n")
                task = self.accept(task, "rollback")
                task = self.update(task, "phase_changed", {"phase": "checking"})
                self.finish(task, 3)

    def test_changed_source_restores_lead_rollback_check(self):
        task = self.create(resume=False, task_type="feature", risk=["migration"], deliverable="review-only")
        task = self.plan(task, [("review", "reviewer")])
        (self.project / "a.py").write_text("changed = True\n")
        task = self.accept(task, "rollback")
        task = self.update(task, "phase_changed", {"phase": "checking"})
        self.finish(task, 3)


class LeadFallbackTests(unittest.TestCase):
    def test_lead_record_does_not_override_failed_role(self):
        decision = policy.evaluate({"task_type": "feature", "risk": ["migration"]})
        evidence = [dict(check, actor=check["role"], passed=True, revision="head")
                    for check in policy.required_checks(decision)]
        for check_id in ("investigation", "architecture", "dependency_plan"):
            with self.subTest(check=check_id):
                lead = {"id": check_id, "role": "lead", "passed": True, "revision": "head"}
                failed = [dict(item, passed=False) if item["id"] == check_id else item for item in evidence]
                task = {"implementation_actors": ["worker"], "evidence": failed + [lead]}
                self.assertFalse(policy.can_finish(decision, task, "head"))
                missing = [item for item in evidence if item["id"] != check_id]
                task["evidence"] = missing + [lead]
                self.assertTrue(policy.can_finish(decision, task, "head"))


class ScopeVocabularyTests(unittest.TestCase):
    def test_unknown_scope_lists_valid_values(self):
        for value in ("architecture", "multi module", "public-api", "", 3, []):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "unknown scope") as error:
                    policy.evaluate({"scope": value})
                for scope in SCOPES:
                    self.assertIn(scope, str(error.exception))
        for value in SCOPES:
            policy.evaluate({"scope": value})


if __name__ == "__main__":
    unittest.main()
