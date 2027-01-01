import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["HARNESS_HOME"] = tempfile.mkdtemp()
os.environ["HARNESS_CODEX_ACCOUNTS"] = tempfile.mkdtemp()
import herdr_role  # noqa: E402


FAKE_HERDR = """
import json
import os
import sys

args = sys.argv[1:]
command = " ".join(args[:2])
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if command == os.environ.get("FAKE_FAIL"):
    print(os.environ.get("FAKE_ERROR", "fake herdr error"), file=sys.stderr)
    sys.exit(1)
if command == "pane split":
    print(json.dumps({"result": {"pane": {"pane_id": "w1:p2"}}}))
elif command == "agent get":
    print(json.dumps({"result": {"type": "agent_info", "agent": {
        "agent_status": "done" if os.path.exists(os.environ["FAKE_LOG"] + ".waited") else os.environ.get("FAKE_STATE", "done")
    }}}))
elif command == "agent read":
    screen = "visible" in args
    print(os.environ.get("FAKE_SCREEN", "") if screen else os.environ.get("FAKE_REPORT", "agent report"))
elif command == "agent wait":
    open(os.environ["FAKE_LOG"] + ".waited", "w").close()
elif command not in ("agent start", "agent prompt", "pane close"):
    sys.exit(99)
"""


FAKE_HC = """
import json
import os
import sys

args = sys.argv[1:]
command = args[0]
log_path = os.environ["FAKE_LOG"]
with open(log_path, "a") as log:
    log.write(json.dumps(args) + "\\n")
with open(log_path) as log:
    commands = [json.loads(line)[0] for line in log]
if command == os.environ.get("HC_FAIL"):
    print(json.dumps({"error": "fake hc error"}), file=sys.stderr)
    sys.exit(1)
if command == "get":
    if args[1] == "t1":
        print(os.environ.get("HC_CALLER", '{"state":"live","turn":0,"status":{"state":"idle"},"labels":{"herdr.space":"s1","herdr.tab":"tab2","other":"ignored"}}'))
    elif "HC_TARGET" in os.environ:
        print(os.environ["HC_TARGET"])
    elif "HC_TURNS" in os.environ:
        with open(log_path) as log:
            seen = [row for row in map(json.loads, log) if row[0] == "get" and row[1] == args[1]]
        turn, state = os.environ["HC_TURNS"].split(",")[len(seen) - 1].split(":")
        print(json.dumps({"state": "finished" if state == "finished" else "live", "turn": int(turn),
                          "status": {"state": state}}))
    else:
        state = os.environ.get("HC_STATE", "idle")
        turn = 0
        if "send" in commands:
            state = os.environ.get("HC_FINAL", "done")
            turn = int(os.environ.get("HC_TURN", "0"))
            if commands[-2] == "send":
                state = os.environ.get("HC_FIRST_POLL", state)
                turn = int(os.environ.get("HC_FIRST_TURN", turn))
        elif "wait" in commands:
            state = os.environ.get("HC_AFTER_WAIT", state)
        print(json.dumps({"state": "finished" if state == "finished" else "live", "turn": turn,
                          "status": {"state": state} if state else None}))
elif command == "run":
    print('{"address":"t8"}')
elif command == "ls":
    names = os.environ.get("HC_NAMES", "").split(",")
    print(json.dumps({"terminals": [{"address": "t5"}, *({"name": name} for name in names)]}))
elif command == "events":
    print("event\\n" * len(os.environ["HC_TURNS"].split(",")))
elif command == "read":
    print(os.environ.get("FAKE_REPORT", "answer    \\nnext  ") if "--lines" in args else
          os.environ.get("FAKE_SCREEN", "") if commands.count("read") >= int(os.environ.get("HC_DIALOG_READ", 1))
          else "")
elif command in ("send", "wait"):
    reason = os.environ.get("HC_" + command.upper(), "status")
    result = {"ended": reason == "status", "reason": reason, "status": {"state": "done"}}
    if command == "send":
        seq = os.environ.get("HC_STARTED_SEQ", "").split(",")
        started = seq[commands.count("send") - 1] if seq and seq[0] else os.environ.get("HC_STARTED", "true")
        result = {"started": started != "false", "wait": result}
    print(json.dumps(result))
elif command not in ("kill", "rm", "label"):
    sys.exit(99)
"""


FAKE_APP = """
import json
import os
import sys

args = sys.argv[1:]
log_path = os.environ["FAKE_LOG"] + ".app"
with open(log_path, "a") as log:
    log.write(json.dumps(args) + "\\n")
with open(log_path) as log:
    done = [json.loads(line)[1] for line in log if json.loads(line)[0] == "do"]
if os.environ.get("APP_FAIL") in args[:2]:
    sys.exit(1)
if args[0] == "ls":
    terminals = [{"terminal": "t1", "pane": "p-t1", "sub_agents": ["t7"]}]
    if "APP_CHILD" in os.environ:
        terminals += [{"terminal": name, "pane": f"p-{name}", "sub_agents": [], "status": "working"}
                      for name in ("t7", "t8")]
    with open(log_path) as log:
        parked = [call[3] for line in log if (call := json.loads(line))[1:2] == ["terminal.park"]]
    for child in filter(None, os.environ.get("APP_CHILDREN", "").split(",")):
        name, status = child.split(":")
        terminals[0]["sub_agents"].append(name)
        if name not in parked:
            terminals.append({"terminal": name, "pane": f"p-{name}", "sub_agents": [], "status": status})
    with open(log_path) as log:
        if sum(json.loads(line)[0] == "ls" for line in log) >= int(os.environ.get("APP_LATE", 1)):
            terminals.append({"terminal": "t8", "pane": "p-t8", "sub_agents": []})
    print(json.dumps({"spaces": [{"tabs": [{"id": "tab2", "terminals": terminals}]}]}))
elif args[0] == "status":
    print(json.dumps({"focused_pane": "p-slot" if done and done[-1] == "pane.split" else "p-user"}))
else:
    print('{"pane": "p-slot"}')
"""


class HerdrRole(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake = self.root / "herdr"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_HERDR)
        fake.chmod(0o700)
        fake = self.root / "hc"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_HC)
        fake.chmod(0o700)
        fake = self.root / "herdr-app"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_APP)
        fake.chmod(0o700)
        fake = self.root / "copilot"
        fake.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n")
        fake.chmod(0o700)
        self.relay = self.enterContext(mock.patch.object(herdr_role, "start_relay"))
        git = shutil.which("git")
        self.assertIsNotNone(git)
        (self.root / "git").symlink_to(git)
        self.enterContext(mock.patch.object(herdr_role.time, "sleep"))
        self.enterContext(mock.patch.object(herdr_role.harness, "STATE", self.root / "state"))
        self.log = self.root / "calls.jsonl"
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": str(self.root),
            "HOME": str(self.root),
            "HERDR_ENV": "1",
            "FAKE_LOG": str(self.log),
        }, clear=True))
        self.choose = self.enterContext(mock.patch.object(
            herdr_role.harness, "choose", return_value=(0, {"home": "/codex account"}, ""),
        ))
        self.pick = self.enterContext(mock.patch.object(
            herdr_role.harness, "pick_verifier", return_value=("agy", ""),
        ))
        self.worker = self.enterContext(mock.patch.object(
            herdr_role.harness, "pick_engine", return_value=("codex", ""),
        ))
        self.packet = self.root / "packet.md"
        self.packet.write_text("Packet text\nwith '$HOME' and spaces.\n")
        self.report = self.root / "report.txt"
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        for role in herdr_role.ROLES:
            (agents / f"{role}.md").write_text(f"---\nname: {role}\n---\n\nRole body.\n")

    def invoke(self, role="worker", *options):
        stdout, stderr = io.StringIO(), io.StringIO()
        self.log.unlink(missing_ok=True)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = herdr_role.main([role, str(self.packet), str(self.report), *options])
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return code, stdout.getvalue(), stderr.getvalue(), calls

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def window_calls(self):
        path = Path(f"{self.log}.app")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def call(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        self.log.unlink(missing_ok=True)
        Path(f"{self.log}.app").unlink(missing_ok=True)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = herdr_role.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue(), self.calls()

    def invoke_app(self, role, *options):
        result = self.call(role, str(self.packet), *options)
        if result[0] == 0:
            self.addCleanup(shutil.rmtree, Path(json.loads(result[1])["report"]).parent, ignore_errors=True)
        return result

    def test_requires_herdr_env(self):
        for value in ("", "0", "true"):
            with self.subTest(value=value), mock.patch.dict(os.environ, HERDR_ENV=value):
                code, _, error, calls = self.invoke()
                self.assertEqual(code, 3)
                self.assertIn("HERDR_ENV", error)
                self.assertIn("HC_TERMINAL_ID", error)
                self.assertEqual(calls, [])
        self.choose.assert_not_called()

    def test_claude_fallback(self):
        self.pick.return_value = ("claude", "quota")
        for role, selection in (
            ("worker", (2, {"home": "/full"}, "")),
            ("worker", (0, None, "")),
            ("reviewer", None),
            ("verifier", None),
            ("planner", (2, {"home": "/full"}, "")),
            ("arch", (0, None, "")),
        ):
            with self.subTest(role=role, selection=selection):
                self.choose.return_value = selection
                (self.root / ".claude" / "agents" / f"{role}.md").unlink(missing_ok=True)
                code, output, error, calls = self.invoke(role)
                self.assertEqual((code, output, error), (0, f"{self.report}\n", ""))
                self.assertEqual(calls[1][3:], ["--kind", "claude", "--pane", "w1:p2", "--", "--agent", role])
                self.assertEqual(calls[3][3], self.packet.read_text())

    def test_scout_runs_on_copilot_auto(self):
        report = str(self.report)
        code, output, error, calls = self.invoke("scout", "--cwd", str(self.root))
        self.assertEqual((code, output, error), (0, f"{report}\n", ""))
        self.assertEqual(calls[0][7:], ["--env", "HARNESS_ROLE=scout", "--no-focus"])
        self.assertEqual(calls[1][3:], [
            "--kind", "copilot", "--pane", "w1:p2", "--", "--model", "auto", "--no-auto-update",
            "--allow-tool", f"write({report})",
        ])
        self.choose.assert_not_called()
        for flag in ("--allow-all", "--allow-all-tools", "--allow-all-paths", "--allow-all-urls", "--yolo"):
            self.assertNotIn(flag, calls[1])

    def test_scout_falls_back_to_claude_without_copilot(self):
        with mock.patch.object(herdr_role, "copilot_binary", return_value=""):
            code, _, error, calls = self.invoke("scout", "--cwd", str(self.root))
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(calls[1][3:], ["--kind", "claude", "--pane", "w1:p2", "--", "--agent", "scout"])
        with mock.patch.object(herdr_role, "copilot_binary", return_value=""):
            code, _, error, calls = self.invoke("scout", "--engine", "copilot", "--cwd", str(self.root))
        self.assertEqual((code, calls), (2, []))
        self.assertEqual(error, "Không có lệnh copilot.\n")

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_scout_grants_only_its_report(self):
        code, output, error, calls = self.invoke_app("scout")
        self.assertEqual((code, error), (0, ""))
        opened = json.loads(output)
        launch = next(call for call in calls if call[0] == "run")
        self.assertEqual(launch[launch.index("--model") + 1], "auto")
        self.assertEqual(launch[launch.index("--allow-tool") + 1], f"write({opened['report']})")
        self.assertIn("copilot", launch)
        for flag in ("--allow-all", "--allow-all-tools", "--allow-all-paths", "--allow-all-urls", "--yolo"):
            self.assertNotIn(flag, launch)

    def test_arch_runs_on_codex(self):
        code, output, error, calls = self.invoke("arch", "--cwd", str(self.root))
        self.assertEqual((code, output, error), (0, f"{self.report}\n", ""))
        self.assertEqual(calls[0][7:], [
            "--env", "HARNESS_ROLE=arch", "--env", "CODEX_HOME=/codex account", "--no-focus",
        ])
        self.assertEqual(calls[1][3:], [
            "--kind", "codex", "--pane", "w1:p2", "--", "-m", "gpt-6.2-sol",
            "-s", "workspace-write", "-a", "on-request", "-c", "tui.animations=true",
            "-c", f'projects={{ {json.dumps(str(self.root))} = {{ trust_level = "trusted" }} }}',
        ])

    def test_arch_falls_back_to_claude(self):
        for selection in ((2, {"home": "/full"}, "Codex hết quota."), (0, None, ""),
                          (0, {"home": "/full", "limits": [{"percent": 1}]}, "single")):
            with self.subTest(selection=selection):
                self.choose.return_value = selection
                code, _, error, calls = self.invoke("arch", "--cwd", str(self.root))
                self.assertEqual((code, error), (0, ""))
                self.assertEqual(calls[1][3:], ["--kind", "claude", "--pane", "w1:p2", "--", "--agent", "arch"])
        self.choose.return_value = (2, {"home": "/full"}, "Codex hết quota.")
        self.assertEqual(self.invoke("arch", "--engine", "codex"), (2, "", "Codex hết quota.\n", []))

    def test_planner_uses_astra_then_opus(self):
        self.choose.return_value = (0, {"home": "/full", "limits": []}, "single")
        calls = self.invoke("planner", "--cwd", str(self.root))[3]
        self.assertIn("gpt-6.3-astra", calls[1])
        self.choose.return_value = (2, {"home": "/full"}, "Codex hết quota.")
        calls = self.invoke("planner", "--cwd", str(self.root))[3]
        self.assertEqual(calls[1][-2:], ["--agent", "planner"])

    def test_engine_override(self):
        for role, engine, suffix in (
            ("worker", "agy", ["--mode", "accept-edits"]),
            ("arch", "codex", ["-c", f'projects={{ {json.dumps(str(self.root))} = {{ trust_level = "trusted" }} }}']),
            ("reviewer", "claude", ["--agent", "reviewer"]),
        ):
            with self.subTest(role=role, engine=engine):
                code, _, error, calls = self.invoke(role, "--engine", engine, "--cwd", str(self.root))
                self.assertEqual((code, error), (0, ""))
                self.assertEqual(calls[1][4], engine)
                self.assertEqual(calls[1][-2:], suffix)
        self.choose.return_value = (2, {"home": "/full"}, "Codex hết quota.")
        self.assertEqual(self.invoke("worker", "--engine", "codex"), (2, "", "Codex hết quota.\n", []))
        self.choose.return_value = (0, {"home": "/full", "limits": [{"percent": 1}]}, "single")
        code, _, error, calls = self.invoke("worker", "--engine", "codex")
        self.assertEqual((code, calls), (2, []))
        self.assertIn("Codex đã tới ngưỡng", error)

    def test_worker_starts_pi_interactively(self):
        model = herdr_role.harness.PI_MODEL
        self.worker.return_value = ("pi", model)
        code, _, error, calls = self.invoke("worker")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(calls[0][7:], ["--env", "HARNESS_ROLE=worker", "--env", "PI_NO_TMUX=1", "--no-focus"])
        self.assertEqual(calls[1][3:], ["--kind", "pi", "--pane", "w1:p2", "--", "-na", "--model", model])
        self.choose.assert_not_called()

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_launches_pi_interactively(self):
        model = herdr_role.harness.PI_MODEL
        self.worker.return_value = ("pi", model)
        code, output, error, calls = self.invoke_app("worker")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["engine"], "pi")
        launch = next(call for call in calls if call[0] == "run")
        self.assertEqual(launch[-6:], ["HARNESS_ROLE=worker", "PI_NO_TMUX=1", "pi", "-na", "--model", model])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_worker_override_pi_uses_the_fixed_model(self):
        model = herdr_role.harness.PI_MODEL
        code, output, error, calls = self.invoke_app("worker", "--engine", "pi")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["engine"], "pi")
        launch = next(call for call in calls if call[0] == "run")
        self.assertEqual(launch[-6:], ["HARNESS_ROLE=worker", "PI_NO_TMUX=1", "pi", "-na", "--model", model])

    def test_pi_is_rejected_outside_its_model_and_role(self):
        self.worker.return_value = ("opencode", "teamorouter/deepseek-v4.1-flash-1214")
        calls = self.invoke("worker")[3]
        self.assertEqual(calls[1][4], "codex")
        for role, options in (("reviewer", ("--engine", "pi")),
                              ("worker", ("--engine", "pi", "--model", "other/model"))):
            with self.subTest(role=role, options=options), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    self.invoke(role, *options)
                self.assertEqual(raised.exception.code, 2)

    def test_worker_defaults_to_helium(self):
        self.worker.return_value = ("agy", "")
        code, _, error, calls = self.invoke("worker")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(calls[1][3:], [
            "--kind", "agy", "--pane", "w1:p2", "--", "--model", "gemini-helium-high",
            "--sandbox", "--new-project", "--mode", "accept-edits",
        ])
        self.choose.assert_not_called()

    def test_worker_uses_claude_when_picker_selects_it(self):
        self.worker.return_value = ("claude", "")
        code, _, error, calls = self.invoke("worker")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(calls[1][3:], ["--kind", "claude", "--pane", "w1:p2", "--", "--agent", "worker"])
        self.choose.assert_not_called()

    def test_agy_commands(self):
        self.assertEqual(herdr_role.agy_commands(), "none")
        settings = self.root / ".gemini" / "antigravity-cli" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"permissions": {"allow": ["command(git)", "read_file(.)", "command(ls)"]}}')
        self.assertEqual(herdr_role.agy_commands(), "command(git), command(ls)")

    def test_model_override(self):
        for engine, flag in (("agy", "--model"), ("codex", "-m"), ("claude", "--model")):
            with self.subTest(engine=engine):
                code, _, error, calls = self.invoke("worker", "--engine", engine, "--model", "other-model")
                self.assertEqual((code, error), (0, ""))
                self.assertEqual(calls[1].count(flag), 1)
                self.assertEqual(calls[1][calls[1].index(flag) + 1], "other-model")

    def test_codex_success(self):
        cwd = str(self.root)
        code, output, error, calls = self.invoke("worker", "--cwd", cwd, "--timeout", "12")
        self.assertEqual((code, output, error), (0, f"{self.report}\n", ""))
        self.assertEqual(self.report.read_text(), "agent report\n")
        name = calls[1][2]
        self.assertRegex(name, r"^[a-z][a-z0-9_-]{0,31}$")
        self.assertEqual(calls, [
            ["pane", "split", "--current", "--direction", "right", "--cwd", cwd,
             "--env", "HARNESS_ROLE=worker", "--env", "CODEX_HOME=/codex account", "--no-focus"],
            ["agent", "start", name, "--kind", "codex", "--pane", "w1:p2", "--",
             "-m", "gpt-6.2-sol", "-s", "workspace-write", "-a", "on-request", "-c", "tui.animations=true",
             "-c", f'projects={{ {json.dumps(cwd)} = {{ trust_level = "trusted" }} }}'],
            ["agent", "read", name, "--source", "visible"],
            ["agent", "prompt", name, "Role body.\n\n" + self.packet.read_text(),
             "--wait", "--timeout", "12000"],
            ["agent", "get", name],
            ["agent", "read", name, "--source", "recent-unwrapped", "--lines", "400"],
            ["pane", "close", "w1:p2"],
        ])
        self.pick.assert_not_called()

    def test_agy_roles_and_research_directory(self):
        names, research_dirs = set(), set()
        with mock.patch.dict(os.environ, FAKE_STATE="idle"), mock.patch.object(tempfile, "tempdir", str(self.root)):
            for role in ("reviewer", "verifier", "researcher", "researcher"):
                with self.subTest(role=role):
                    code, _, error, calls = self.invoke(role, "--cwd", str(self.root))
                    self.assertEqual((code, error), (0, ""))
                    cwd = Path(calls[0][6])
                    if role == "researcher":
                        self.assertEqual(cwd.parent, self.root)
                        self.assertEqual(list(cwd.iterdir()), [])
                        self.assertNotIn(cwd, research_dirs)
                        research_dirs.add(cwd)
                    else:
                        self.assertEqual(cwd, self.root)
                    self.assertEqual(calls[0][7:], ["--env", f"HARNESS_ROLE={role}", "--no-focus"])
                    name = calls[1][2]
                    self.assertNotIn(name, names)
                    names.add(name)
                    self.assertEqual(calls[1][3:], [
                        "--kind", "agy", "--pane", "w1:p2", "--",
                        "--model", "gemini-helium-medium" if role == "researcher" else "gemini-4-neon-low",
                        "--sandbox", "--new-project",
                    ])
                    self.assertEqual(calls[3][-2:], ["--timeout", "1800000"])
        self.choose.assert_not_called()

    def test_researcher_codex_fallback(self):
        self.pick.return_value = ("claude", "quota")
        with mock.patch.object(tempfile, "tempdir", str(self.root)):
            for limits in (None, [{"percent": 0.79}]):
                account = {"home": "/codex account"}
                if limits is not None:
                    account["limits"] = limits
                with self.subTest(limits=limits):
                    self.choose.return_value = (0, account, "")
                    code, output, error, calls = self.invoke("researcher", "--cwd", str(self.root))
                    self.assertEqual((code, output, error), (0, f"{self.report}\n", ""))
                    cwd = Path(calls[0][6])
                    self.assertEqual(cwd.parent, self.root)
                    self.assertEqual(list(cwd.iterdir()), [])
                    self.assertEqual(calls[0][7:], [
                        "--env", "HARNESS_ROLE=researcher", "--env", "CODEX_HOME=/codex account", "--no-focus",
                    ])
                    self.assertEqual(calls[1][3:], [
                        "--kind", "codex", "--pane", "w1:p2", "--", "--search",
                        "-m", "gpt-6.2-sol", "-s", "workspace-write", "-a", "on-request",
                        "-c", "tui.animations=true",
                        "-c", f'projects={{ {json.dumps(str(cwd))} = {{ trust_level = "trusted" }} }}',
                    ])
            for selection, expected in (
                ((2, {"home": "/full"}, "Codex hết quota."), "Codex hết quota."),
                ((0, None, ""), "Không có tài khoản Codex khả dụng."),
                ((0, {"home": "/full", "limits": [{"percent": 0.8}]}, "single"), "Codex đã tới ngưỡng"),
                ((0, {"home": "/full", "limits": [{"percent": 1}]}, "single"), "Codex đã tới ngưỡng"),
            ):
                with self.subTest(selection=selection):
                    self.choose.return_value = selection
                    code, output, error, calls = self.invoke("researcher", "--cwd", str(self.root))
                    self.assertEqual((code, output, calls), (2, "", []))
                    self.assertIn(expected, error)
            self.choose.reset_mock()
            for engine in ("claude", "agy"):
                with self.subTest(override=engine):
                    code, _, error, calls = self.invoke("researcher", "--engine", engine, "--cwd", str(self.root))
                    self.assertEqual((code, error), (0, ""))
                    self.assertEqual(calls[1][4], engine)
            self.choose.assert_not_called()
            self.pick.return_value = ("agy", "")
            self.choose.return_value = (0, {"home": "/codex account"}, "")
            code, _, error, calls = self.invoke("researcher", "--engine", "codex", "--cwd", str(self.root))
            self.assertEqual((code, error), (0, ""))
            self.assertEqual(calls[1][4], "codex")
            self.assertEqual(calls[1][8:11], ["--search", "-m", "gpt-6.2-sol"])

    def test_command_failures_keep_pane_and_report_herdr_error(self):
        for command, message in (
            ("agent start", "agent_not_ready"), ("agent prompt", "agent_prompt_stalled"),
            ("agent prompt", "timeout"), ("agent get", "agent_not_found"),
            ("agent read", "read failed"), ("pane close", "close failed"),
        ):
            with self.subTest(command=command, message=message), mock.patch.dict(os.environ, {
                "FAKE_FAIL": command, "FAKE_ERROR": message,
            }):
                self.report.unlink(missing_ok=True)
                code, output, error, calls = self.invoke()
                self.assertEqual((code, output), (4, ""))
                self.assertIn(f"pane=w1:p2 agent={calls[1][2]} state=", error)
                self.assertIn(message, error)
                if command != "pane close":
                    self.assertNotIn(["pane", "close", "w1:p2"], calls)
                    self.assertFalse(self.report.exists())

    def test_stalled_codex_waits_if_working(self):
        with mock.patch.dict(os.environ, FAKE_FAIL="agent prompt", FAKE_ERROR="agent_prompt_stalled",
                             FAKE_STATE="working"):
            code, output, error, calls = self.invoke()
        self.assertEqual((code, output, error), (0, f"{self.report}\n", ""))
        self.assertEqual(calls[5][:10], [
            "agent", "wait", calls[1][2], "--until", "idle", "--until", "done",
            "--until", "blocked", "--timeout",
        ])
        self.assertEqual(sum(call[:2] == ["agent", "prompt"] for call in calls), 1)
        self.assertEqual(self.report.read_text(), "agent report\n")

    def test_unsettled_states_keep_pane(self):
        for state in ("blocked", "unknown", "working"):
            with self.subTest(state=state), mock.patch.dict(os.environ, FAKE_STATE=state):
                code, output, error, calls = self.invoke()
                self.assertEqual((code, output), (4, ""))
                self.assertIn(f"pane=w1:p2 agent={calls[1][2]} state={state}", error)
                self.assertEqual(calls[-1], ["agent", "get", calls[1][2]])
                self.assertFalse(self.report.exists())

    def test_startup_dialog_is_never_typed_into(self):
        for screen in ("Hooks need\n  review", "Enter to confirm", "trust this folder", "Quick safety check"):
            with self.subTest(screen=screen), mock.patch.dict(os.environ, FAKE_SCREEN=screen):
                code, _, error, calls = self.invoke("scout")
                self.assertEqual(code, 4)
                self.assertIn("startup dialog", error)
                self.assertNotIn(["agent", "prompt"], [c[:2] for c in calls])

    def test_empty_report_keeps_pane(self):
        with mock.patch.dict(os.environ, FAKE_REPORT="   "):
            code, output, error, calls = self.invoke()
        self.assertEqual((code, output), (5, ""))
        self.assertIn("empty report", error)
        self.assertEqual(calls[-1][:2], ["agent", "read"])
        self.assertFalse(self.report.exists())


    @mock.patch.dict(os.environ, HC_TERMINAL_ID="t1")
    def test_legacy_takes_precedence(self):
        code, _, error, calls = self.invoke("scout")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(calls[0][:2], ["pane", "split"])

    @mock.patch.dict(os.environ, HERDR_ENV="0", HC_TERMINAL_ID="t1", HC_STATE="", HC_AFTER_WAIT="idle")
    def test_app_opens_a_live_terminal(self):
        cwd = str(self.root)
        code, output, error, calls = self.invoke_app("worker", "--cwd", cwd)
        self.assertEqual(code, 0, error)
        opened = json.loads(output)
        self.assertEqual({key: opened[key] for key in ("address", "name", "state", "engine")},
                         {"address": "t8", "name": "worker", "state": "live", "engine": "codex"})
        launch = next(call for call in calls if call[0] == "run")
        self.assertEqual(launch, [
            "run", "--bg", "--json", "--name", "worker", "--cwd", cwd, "--label", "herdr.space=s1",
            "--label", "herdr.tab=tab2", "--", "env", "HARNESS_ROLE=worker", "CODEX_HOME=/codex account",
            "codex", *herdr_role.AGENT_ARGS["codex"],
            "-c", f'projects={{ {json.dumps(cwd)} = {{ trust_level = "trusted" }} }}', "--no-daemon"])
        prompt = next(call[-1] for call in calls if call[0] == "send")
        self.assertTrue(prompt.startswith("Role body.\n\n" + self.packet.read_text()))
        self.assertIn(opened["report"], prompt)
        self.assertTrue({"kill", "rm"}.isdisjoint(call[0] for call in calls))
        self.relay.assert_called_once_with("t8", 0, Path(opened["report"]), "")

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_engine_prompts(self):
        for engine, writes in (("agy", True), ("claude", False)):
            with self.subTest(engine=engine):
                code, output, error, calls = self.invoke_app("reviewer", "--engine", engine, "--name", "check")
                self.assertEqual((code, error), (0, ""))
                report = json.loads(output)["report"]
                launch = next(call for call in calls if call[0] == "run")
                self.assertEqual(launch[launch.index("--name") + 1], "check")
                self.assertEqual("--add-dir" in launch, writes)
                prompt = next(call[-1] for call in calls if call[0] == "send")
                self.assertEqual(report in prompt, writes)
                self.assertIn("Never run `hc`", prompt)
                session = self.relay.call_args.args[3]
                self.assertEqual(session, "" if writes else launch[launch.index("--session-id") + 1])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", HC_NAMES="reviewer,reviewer-2")
    def test_app_second_terminal_gets_the_next_name(self):
        _, output, _, _ = self.invoke_app("reviewer")
        self.assertEqual(json.loads(output)["name"], "reviewer-3")

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_start_failures_keep_the_terminal(self):
        for settings, message in (
            ({"FAKE_SCREEN": "Hooks need\n  review"}, "startup dialog"),
            ({"HC_STATE": "blocked"}, "blocked"),
            ({"HC_STARTED": "false", "HC_FIRST_POLL": "blocked"}, "blocked"),
            ({"HC_FAIL": "send"}, "fake hc error"),
        ):
            with self.subTest(settings=settings), mock.patch.dict(os.environ, settings):
                code, output, error, calls = self.invoke_app("scout")
                self.assertEqual((code, output), (4, ""))
                self.assertIn("terminal=t8 agent=scout", error)
                self.assertIn(message, error)
                self.assertTrue({"kill", "rm"}.isdisjoint(call[0] for call in calls))
                self.assertEqual(self.relay.called, "HC_STARTED" in settings or "HC_FAIL" in settings)
                self.relay.reset_mock()

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", HC_STARTED="false")
    def test_app_late_start_sends_once(self):
        for poll, turn, code, sends in (("working", "0", 0, 1), ("idle", "1", 0, 1), ("idle", "0", 4, 2)):
            clock = iter(range(0, 1000, 5))
            with self.subTest(poll=poll, turn=turn), mock.patch.dict(os.environ, HC_FINAL=poll, HC_TURN=turn), \
                    mock.patch.object(herdr_role.time, "monotonic", side_effect=lambda: next(clock)):
                got, _, error, calls = self.invoke_app("scout")
                self.assertEqual(got, code, error)
                self.assertEqual([call[0] for call in calls].count("send"), sends)

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", HC_STARTED_SEQ="false,true")
    def test_app_first_send_rejected_then_retry_starts(self):
        with mock.patch.dict(os.environ, HC_FINAL="idle", HC_TURN="0"):
            code, _, error, calls = self.invoke_app("scout")
        self.assertEqual(code, 0, error)
        sends = [call for call in calls if call[0] == "send"]
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[0][-1], sends[1][-1])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", HC_STARTED="false")
    @mock.patch.dict(os.environ, HC_DIALOG_READ="2", FAKE_SCREEN="trust this folder")
    def test_app_prompt_does_not_resend_over_dialog(self):
        with mock.patch.dict(os.environ, HC_FINAL="idle", HC_TURN="0"):
            code, _, error, calls = self.invoke_app("scout")
        self.assertEqual(code, 4)
        self.assertIn("startup dialog", error)
        self.assertEqual([call[0] for call in calls].count("send"), 1)

    def test_app_prompt_timeout_is_not_resent(self):
        backend = herdr_role.HerdrApp()
        failure = RuntimeError("hc send timed out after 90s.")
        failure.__cause__ = subprocess.TimeoutExpired(["hc", "send"], 90)
        with mock.patch.object(backend, "command", side_effect=failure) as command:
            with self.assertRaises(RuntimeError):
                backend.prompt("t8", "do it", 0)
        self.assertEqual(command.call_count, 1)

    def test_app_prompt_delayed_state_update_is_not_resent(self):
        for delayed in ({"state": "live", "turn": 4, "status": {"state": "working"}},
                        {"state": "live", "turn": 5, "status": {"state": "idle"}}):
            with self.subTest(delayed=delayed):
                backend = herdr_role.HerdrApp()
                sends = []
                polls = iter([{"state": "live", "turn": 4, "status": {"state": "idle"}}, delayed])

                def command(*args, **kwargs):
                    if args[0] == "send":
                        sends.append(args)
                        return json.dumps({"started": False})
                    if args[0] == "get":
                        return json.dumps(next(polls))
                    if args[0] == "read":
                        return ""
                    raise AssertionError(args)

                with mock.patch.object(backend, "command", side_effect=command):
                    backend.prompt("t8", "go", 4)
                self.assertEqual(len(sends), 1)

    def test_app_prompt_retries_done_pane(self):
        backend = herdr_role.HerdrApp()
        sends = []

        def command(*args, **kwargs):
            if args[0] == "send":
                sends.append(args)
                return json.dumps({"started": len(sends) > 1})
            if args[0] == "get":
                return json.dumps({"state": "live", "turn": 4, "status": {"state": "done"}})
            if args[0] == "read":
                return ""
            raise AssertionError(args)

        with mock.patch.object(backend, "command", side_effect=command):
            backend.prompt("t8", "go", 4)
        self.assertEqual(len(sends), 2)

    def test_app_prompt_rejects_non_boolean_started(self):
        for reply in ("{}", '{"started": "yes"}', "not json"):
            with self.subTest(reply=reply):
                backend = herdr_role.HerdrApp()
                sends = []

                def command(*args, **kwargs):
                    if args[0] == "send":
                        sends.append(args)
                        return reply
                    raise AssertionError(args)

                with mock.patch.object(backend, "command", side_effect=command):
                    with self.assertRaises(RuntimeError):
                        backend.prompt("t8", "go", 4)
                self.assertEqual(len(sends), 1)

    def test_app_prompt_polls_are_spaced(self):
        backend = herdr_role.HerdrApp()
        events = []
        sends = []

        def command(*args, **kwargs):
            if args[0] == "send":
                sends.append(args)
                return json.dumps({"started": len(sends) > 1})
            if args[0] == "get":
                events.append("get")
                return json.dumps({"state": "live", "turn": 4, "status": {"state": "idle"}})
            if args[0] == "read":
                events.append("read")
                return ""
            raise AssertionError(args)

        with mock.patch.object(backend, "command", side_effect=command), \
                mock.patch.object(herdr_role.time, "sleep", side_effect=lambda _: events.append("sleep")):
            backend.prompt("t8", "go", 4)
        gets = [index for index, event in enumerate(events) if event == "get"]
        for left, right in zip(gets, gets[1:]):
            self.assertIn("sleep", events[left:right])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", APP_CHILD="1")
    def test_app_stacks_under_the_last_child(self):
        self.assertEqual(self.invoke_app("reviewer")[0], 0)
        done = [call for call in self.window_calls() if call[0] == "do"]
        self.assertEqual([call[1] for call in done], ["pane.split", "pane.focus", "pane.swap", "pane.rename", "pane.close"])
        self.assertEqual(done[0][2:6], ["--direction", "down", "--pane", "p-t7"])
        self.assertEqual(done[1][2:], ["--pane", "p-user"])
        self.assertEqual(done[2][2:], ["--pane", "p-t8", "--target", "p-slot"])
        self.assertEqual(done[3][2:], ["--pane", "p-t8", "--name", "reviewer"])
        self.assertEqual(done[4][2:], ["--pane", "p-slot"])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", APP_CHILDREN="t4:done,t5:working,t6:idle")
    def test_app_parks_resting_roles_past_three_panes(self):
        for children, parked in (("t4:done,t5:working,t6:idle", ["t4"]), ("t4:working,t5:blocked,t6:working", []),
                                 ("t4:done,t5:done", []), ("user:done,t5:done,t6:working", ["t5"])):
            with self.subTest(children=children), mock.patch.dict(os.environ, APP_CHILDREN=children):
                self.assertEqual(self.invoke_app("reviewer")[0], 0)
                self.assertEqual([call[3] for call in self.window_calls() if call[1:2] == ["terminal.park"]], parked)

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_send(self):
        hidden = '{"address":"t8","name":"scout","parent":"t1","turn":1,"state":"live","status":{"state":"done"},"labels":{}}'
        shown = hidden.replace('"labels":{}', '"labels":{"herdr.tab":"tab2"}')
        for target, labelled in ((hidden, True), (shown, False)):
            with self.subTest(labelled=labelled), mock.patch.dict(os.environ, HC_TARGET=target):
                code, output, error, calls = self.call("send", "scout", "who calls add?")
                self.assertEqual((code, error, json.loads(output)["sent"]), (0, "", True))
                self.assertEqual(calls[-1], ["send", "--json", "--", "t8", "who calls add?"])
                self.assertEqual([call for call in calls if call[0] == "label"],
                                 [["label", "t8", "herdr.space=s1", "herdr.tab=tab2"]] if labelled else [])
        for target in (shown.replace('"done"', '"working"'), shown.replace('"done"', '"blocked"'),
                       shown.replace('"parent":"t1"', '"parent":"t5"')):
            with self.subTest(target=target), mock.patch.dict(os.environ, HC_TARGET=target):
                code, _, error, calls = self.call("send", "scout", "--file", str(self.packet))
                self.assertEqual((code, [call[0] for call in calls]), (4, ["get"]))
                self.assertIn("scout", error)

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_send_moves_a_full_codex_role(self):
        live = json.dumps({"address": "t8", "name": "worker", "parent": "t1", "turn": 1, "state": "live",
                           "status": {"state": "done"}, "labels": {"herdr.tab": "tab2"}})
        session = "01a2c6c2-bfce-7f33-8a5e-8b801d5f605a"
        logs = self.root / "sessions" / "2026" / "12" / "30"
        logs.mkdir(parents=True)
        (logs / f"rollout-2026-12-30T18-43-01-{session}.jsonl").write_text('{"text":"write to /tmp/r/report.md"}\n')
        (logs / f"rollout-2026-12-30T19-00-00-{session[::-1]}.jsonl").write_text('{"text":"read /tmp/r/report.md"}\n')
        argv = ("env", "HARNESS_ROLE=worker", "CODEX_HOME=/one", "codex", "-m", "x")
        free, full = [{"percent": 0.3}], [{"percent": 0.9}]
        for active, limits, name, moved in (("/two", full, "worker", True), ("/two", free, "worker", False),
                                            ("/two", [], "worker", False), ("/one", full, "worker", False),
                                            ("/two", full, "other", False)):
            herdr_role.save_codex_role("t8", name, "/repo", "/one", argv, "/tmp/r/report.md")
            self.choose.return_value = (0, {"home": active}, "")
            ended = []
            with self.subTest(active=active, limits=limits, name=name), \
                    mock.patch.object(herdr_role.harness, "CODEX_MAIN", self.root), \
                    mock.patch.object(herdr_role.harness, "codex_limits", return_value=limits), \
                    mock.patch.object(herdr_role.HerdrApp, "end", lambda _, terminal: ended.append(terminal["address"])), \
                    mock.patch.dict(os.environ, HC_TARGET=live):
                code, _, error, calls = self.call("send", "worker", "go on")
                self.assertEqual((code, ended), (0, ["t8"] if moved else []), error)
                self.assertEqual(calls[-1], ["send", "--json", "--", "t8", "go on"])
                runs = [call for call in calls if call[0] == "run"]
                self.assertEqual([call[call.index("--") + 1:] for call in runs], [
                    ["env", "HARNESS_ROLE=worker", "CODEX_HOME=/two", "codex", "resume", "-m", "x", session]] if moved else [])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", APP_LATE="4")
    def test_app_waits_for_the_first_pane(self):
        self.assertEqual(self.invoke_app("reviewer")[0], 0)
        self.assertEqual([call[0] for call in self.window_calls()].count("ls"), 4)

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1", APP_CHILD="1")
    def test_app_window_problems(self):
        for settings, code, last in (({"APP_FAIL": "pane.swap"}, 0, "pane.close"), ({"APP_FAIL": "pane.close"}, 0, "pane.close"), ({"APP_FAIL": "ls"}, 0, None),
                                     ({"APP_FAIL": "terminal.park", "APP_CHILDREN": "t4:done,t5:done"}, 0, "pane.close"),
                                     ({"HC_FAIL": "run"}, 4, "pane.close")):
            with self.subTest(settings=settings), mock.patch.dict(os.environ, settings):
                self.assertEqual(self.invoke_app("reviewer")[0], code)
                done = [call[1] for call in self.window_calls() if call[0] == "do"]
                self.assertEqual(done[-1] if done else None, last)

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t1")
    def test_app_run(self):
        code, output, _, calls = self.call("run", "tests", "--cwd", str(self.root), "--", "bun", "test", "--bail")
        self.assertEqual((code, json.loads(output)), (0, {"address": "t8", "name": "tests", "state": "live"}))
        launch = next(call for call in calls if call[0] == "run")
        self.assertEqual(launch[-5:], ["program", "t1", "bun", "test", "--bail"])
        for command in (("claude",), ("sh", "-c", "A=1 claude"), ("env", "A=1", "claude"), ("env", "-u", "HOME", "claude"), ("timeout", "-s", "KILL", "9", "claude"),
                        ("timeout", "9", "sh", "-c", "claude"), ("sh", "-c", "git push"), ("sh", "-c", "cd x && claude"), ("timeout", "60", "codex"), ("agy", "-p", "x"), ("sh", "-c", "codex exec x"), ("git", "push")):
            with self.subTest(command=command):
                self.assertEqual(self.call("run", "x", "--", *command)[::3], (2, []))

    def follow(self, turns, contents, session=""):
        self.log.unlink(missing_ok=True)
        report = self.root / "report.md"
        report.unlink(missing_ok=True)
        if contents is not None:
            report.write_text(contents)
        with mock.patch.dict(os.environ, HC_TURNS=turns), contextlib.redirect_stderr(io.StringIO()):
            code = herdr_role.Relay("t8", "t1", 0, report, session).run()
        return code, [call[-1] for call in self.calls() if call[0] == "send"], report

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t8")
    def test_relay_reports_each_turn_once(self):
        code, sent, report = self.follow("0:idle,1:working,1:done,1:done,2:done,2:finished", "VERDICT: PASS")
        self.assertEqual((code, len(sent), sent[0]), (0, 2, "VERDICT: PASS"))
        self.assertIn(str(report), sent[1])
        self.assertEqual(report.read_text(), "answer\nnext\n")

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t8")
    def test_relay_last_turn_before_exit(self):
        self.assertEqual(self.follow("0:working,1:finished", "last words")[:2], (0, ["last words"]))
        self.assertEqual(self.follow("0:working,1:finished", None)[:2], (0, []))

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t8")
    def test_relay_reads_claude_transcript(self):
        folder = self.root / ".claude" / "projects" / "-x"
        folder.mkdir(parents=True)
        rows = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "Entry: a.py:3"}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}}, {"type": "x"}]
        (folder / "sid.jsonl").write_text("\n".join(map(json.dumps, rows)))
        self.assertEqual(self.follow("1:done,1:finished", None, "sid")[:2], (0, ["Entry: a.py:3"]))
        _, sent, report = self.follow("1:done,2:done,2:finished", None, "sid")
        self.assertEqual((len(sent), sent[0]), (2, "Entry: a.py:3"))
        self.assertIn(str(report), sent[1])

    @mock.patch.dict(os.environ, HERDR_ENV="", HC_TERMINAL_ID="t8", HC_FAIL="get")
    def test_relay_gives_up_when_the_terminal_is_gone(self):
        self.assertEqual(self.follow("1:done", "x")[:2], (1, []))

    def test_message_is_not_resent_after_a_timeout(self):
        backend = mock.Mock()
        backend.terminal.return_value = {"state": "live", "turn": 2, "status": {"state": "idle"}}
        error = RuntimeError("timed out")
        error.__cause__ = herdr_role.subprocess.TimeoutExpired("hc", 120)
        for side_effect, calls in ((error, 1), (RuntimeError("blocked"), 5)):
            with self.subTest(calls=calls):
                backend.command.reset_mock()
                backend.command.side_effect = side_effect
                with self.assertRaises(RuntimeError):
                    herdr_role.deliver(backend, "t1", "x")
                self.assertEqual(backend.command.call_count, calls)

    def test_message_retries_after_started_false(self):
        backend = mock.Mock()
        backend.terminal.return_value = {"state": "live", "turn": 2, "status": {"state": "idle"}}
        backend.command.side_effect = [json.dumps({"started": False}), json.dumps({"started": True})]
        herdr_role.deliver(backend, "t1", "x")
        self.assertEqual(backend.command.call_count, 2)

    def test_message_does_not_resend_when_the_parent_turn_advanced(self):
        backend = mock.Mock()
        backend.terminal.side_effect = [
            {"state": "live", "turn": 2, "status": {"state": "idle"}},
            {"state": "live", "turn": 3, "status": {"state": "working"}},
        ]
        backend.command.return_value = json.dumps({"started": False})
        herdr_role.deliver(backend, "t1", "x")
        self.assertEqual(backend.command.call_count, 1)

    def test_message_is_not_resent_when_the_result_is_unreadable(self):
        backend = mock.Mock()
        backend.terminal.return_value = {"state": "live", "turn": 2, "status": {"state": "idle"}}
        backend.command.return_value = "not json"
        with self.assertRaises(RuntimeError):
            herdr_role.deliver(backend, "t1", "x")
        self.assertEqual(backend.command.call_count, 1)

    def test_message_to_working_parent_is_not_treated_as_delivered(self):
        backend = mock.Mock()
        backend.terminal.return_value = {"state": "live", "turn": 2, "status": {"state": "working"}}
        backend.command.return_value = json.dumps({"started": False})
        with self.assertRaises(RuntimeError):
            herdr_role.deliver(backend, "t1", "x")
        self.assertEqual(backend.command.call_count, 1)

    def test_message_retries_after_error_while_parent_is_working(self):
        backend = mock.Mock()
        backend.terminal.return_value = {"state": "live", "turn": 2, "status": {"state": "working"}}
        backend.command.side_effect = [RuntimeError("busy"), json.dumps({"started": True})]
        herdr_role.deliver(backend, "t1", "x")
        self.assertEqual(backend.command.call_count, 2)

    def test_message_waits_for_working_parent_to_become_idle_before_retry(self):
        backend = mock.Mock()
        backend.terminal.side_effect = [
            {"state": "live", "turn": 2, "status": {"state": "working"}},
            {"state": "live", "turn": 2, "status": {"state": "working"}},
            {"state": "live", "turn": 2, "status": {"state": "idle"}},
        ]
        backend.command.side_effect = [json.dumps({"started": False}), json.dumps({"started": True})]
        herdr_role.deliver(backend, "t1", "x")
        self.assertEqual(backend.command.call_count, 2)

    def test_long_report_is_cut_and_linked(self):
        report = self.root / "report.md"
        report.write_text("word " * 500)
        text = herdr_role.message_for(report, False)
        self.assertLess(len(text), herdr_role.SHORT_REPORT + 100)
        self.assertTrue(text.endswith(str(report)))


if __name__ == "__main__":
    unittest.main()
