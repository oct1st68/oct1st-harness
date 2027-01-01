import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(os.environ.get("FLOW_TEST_ROOT", Path(__file__).resolve().parents[2]))


class GateDifferentialTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.temp = temp
        self.home = temp / "home"
        self.home.mkdir()
        self.project = temp / "token-dashboard"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        self.alias = temp / "alias"
        self.alias.symlink_to(self.project, target_is_directory=True)
        self.packet = temp / "packet-token-refresh.md"
        self.packet.write_text("packet")
        self.doc = self.home / ".claude/skills/flow/references/herdr.md"
        self.doc.parent.mkdir(parents=True)
        self.doc.write_text("role instructions")
        with tarfile.open(ROOT / "tests/fixtures/flow-baseline.tar.gz") as archive:
            archive.extractall(temp / "baseline", filter="data")
        self.baseline = temp / "baseline/live/harness/harness.py"
        self.current = Path(__file__).with_name("harness.py")

    def run_events(self, implementation, events, cwd=None, role=None):
        env = {**os.environ, "HOME": str(self.home), "HC_TERMINAL_ID": "t1", "HERDR_ENV": "",
               "HARNESS_HOME": str(self.temp / ("old" if implementation == self.baseline else "new"))}
        if role:
            env["HARNESS_ROLE"] = role
        session = f"t-{len(events)}"

        def hook(name, event):
            payload = {"session_id": session, "cwd": str(cwd or self.project), **event}
            result = subprocess.run([sys.executable, str(implementation), "hook", name],
                                    input=json.dumps(payload), text=True, capture_output=True, env=env, check=True)
            if name == "pretool" and result.stdout:
                return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
            return None

        hook("prompt", {"prompt": "/flow"})
        hook("pretool", self.event("Read", file_path=str(self.doc)))
        return [hook("pretool", event) for event in events]

    def event(self, tool, **args):
        return {"tool_name": tool, "tool_input": args}

    def test_p1_everyday_commands_and_files_match_baseline(self):
        state = "flow-" + "1" * 32
        role = "python3 ~/.claude/harness/herdr_role.py"
        commands = [
            "hc kill t3", "hc rm t3", "hc list", "hc run npm test", "hc wait t3 --timeout 540",
            "npm test", "python3 run_tests.py", f"tail -20 {self.packet}", "ls /tmp", "mktemp -d", "date", "pwd",
            "git status --short", "git diff --stat", "git diff --cached --stat", "git log --oneline -10",
            "git branch --show-current", f"git diff > {self.packet}", "git add .", "git commit -m test",
            "harness worker", "harness worker --model", "harness verifier", "harness ledger",
            "harness ledger add worker=pi verdict=pass", "harness runs", "harness comments",
            "harness overnight status", "harness gate status", "harness pi failed pi",
            f"harness task cancel {state} --version 1 --operation cancel",
            f"harness task reopen {state} --version 2 --operation reopen",
            f"harness worktree create {state} --base HEAD", "harness task --help",
            f"{role} send t3 \"line one\\nline two\"", f'{role} send t3 "Check $HOME"',
            f"{role} run -- npm test", "git status", "git log --oneline -5",
            "git diff --no-ext-diff --no-textconv --stat", "hc wait --children any --timeout 540",
            "hc read t3 --lines 40", "harness doctor", "harness task list",
            f"{role} worker {self.packet} --cwd {self.project}", f"{role} send t3 okay",
            f"cat {self.packet}",
        ]
        events = [self.event("Bash", command=command.replace("\\n", "\n")) for command in commands]
        events += [self.event(tool) for tool in ("AskUserQuestion", "Skill", "ToolSearch")]
        for name in ("memory.md", "plans/plan.md", "tool-results/result.md", "skills/other/references/guide.md", "settings.json"):
            path = self.home / ".claude" / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("existing")
            events += [self.event(tool, file_path=str(path), content="updated", new_string="updated")
                       for tool in ("Read", "Write", "Edit")]
        for name in ("spec.md", "facts.json", "acceptance.json", "event.json"):
            events.append(self.event("Write", file_path=str(self.temp / name), content="fixture"))
        events.append(self.event("Edit", file_path=str(self.packet), old_string="packet", new_string="revised"))
        old = self.run_events(self.baseline, events)
        new = self.run_events(self.current, events)
        self.assertEqual([(event, a, b) for event, a, b in zip(events, old, new) if a != b], [])

    def test_launch_from_home_claude_alias_and_token_project(self):
        role = "python3 ~/.claude/harness/herdr_role.py"
        for cwd in (self.home, self.home / ".claude", self.alias, self.project):
            with self.subTest(cwd=cwd):
                events = [self.event("Read", file_path=str(self.doc)),
                          self.event("Write", file_path=str(self.packet), content="packet"),
                          self.event("Bash", command=f"{role} worker {self.packet} --cwd {cwd}")]
                self.assertEqual(self.run_events(self.current, events, cwd), [None] * 3)

    def test_secrets_are_scoped_to_targets(self):
        allowed = ["src/tokenizer.py", "design-tokens.json", "auth/login.py"]
        denied = ["passwords.txt", "private_key.txt", "api_keys.json", ".env.dev", "example.pem", "id_rsa"]
        for relative in allowed + denied:
            path = self.project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("value")
        events = [self.event("Read", file_path=relative, limit=1) for relative in allowed + denied]
        self.assertEqual(self.run_events(self.current, events), [None] * 3 + ["deny"] * 6)

    def test_worker_edit_budget_resets_each_user_prompt(self):
        env = {**os.environ, "HOME": str(self.home), "HC_TERMINAL_ID": "t1", "HARNESS_ROLE": "worker",
               "HARNESS_HOME": str(self.temp / "worker-state"), "HERDR_ENV": ""}
        root = "/fixture-project"

        def hook(name, event):
            payload = {"session_id": "worker", "cwd": root, **event}
            return subprocess.run([sys.executable, str(self.current), "hook", name],
                                  input=json.dumps(payload), text=True, capture_output=True, env=env, check=True)

        for index in range(3):
            hook("prompt", {"prompt": f"apply {index}"})
            result = hook("pretool", self.event("Write", file_path=f"{root}/new{index}.py", content="pass"))
            self.assertEqual(result.stdout, "")
