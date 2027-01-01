import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

os.environ["HARNESS_HOME"] = tempfile.mkdtemp()
os.environ["HARNESS_CODEX_ACCOUNTS"] = tempfile.mkdtemp()
import harness as h  # noqa: E402


def setUpModule():
    saved = {key: os.environ.pop(key) for key in ("HERDR_ENV", "HC_TERMINAL_ID", "HARNESS_ROLE") if key in os.environ}
    unittest.addModuleCleanup(os.environ.update, saved)


def decision(command):
    verdict = h.check_bash(command)
    return verdict[0] if verdict else None


class Guards(unittest.TestCase):
    def test_bash(self):
        cases = {
            "git status": None,
            "git log -n 5": None,
            "git commit -m 'docs: explain -n and --no-verify'": None,
            "git commit -uno -m x": None,
            "git commit -Fnotes.txt": None,
            "git commit -mconfig": None,
            "git commit -m '-n is bad'": None,
            "git commit -am 'mention core.hooksPath'": None,
            "git config --get core.hooksPath": None,
            "git grep core.hooksPath": None,
            "git config core.hooksPath /dev/null": "deny",
            "cat > R.md <<'EOF'\ndocker run -d postgres\ngit push\nEOF": None,
            "git commit -F - <<'EOF'\nfix: don't use -n here\nEOF": None,
            "bash <<EOF\ngit push\nEOF": "ask",
            "cat <<EOF\nx\nEOF\ngit push": "ask",
            "git add . # stage\ngit commit --no-verify -m x": "deny",
            "echo a#b; git commit --no-verify": "deny",
            "echo '# x'; git push": "ask",
            "timeout 60 git push": "ask",
            "if true; then git push; fi": "ask",
            "gh pr -R o/r create": "ask",
            "gh api graphql -f query='query{viewer{login}}'": None,
            "gh api graphql -f query='mutation{x}'": "ask",
            "docker run --help": None,
            "echo 'git push'": None,
            "git commit --no-verify -m x": "deny",
            "git commit -nm x": "deny",
            "git -C /r commit -m x -n": "deny",
            "git -c core.hooksPath=/dev/null commit -m x": "deny",
            "LEFTHOOK=0 git push": "deny",
            "cd /r && git -C /r push origin main": "ask",
            "bash -c 'git push'": "ask",
            "git add -A\ngit push": "ask",
            "git push; git commit --no-verify": "deny",
            "gh pr view 1": None,
            "gh pr create --fill": "ask",
            "gh api repos/o/r": None,
            "gh api -X DELETE repos/o/r": "ask",
            "gh api repos/o/r/issues -f title=x": "ask",
            "gh api -X GET search/issues -f q=x": None,
            "docker ps": None,
            "docker compose up -d": None,
            "docker run --rm alpine true": None,
            "docker run -d postgres": "deny",
            "sudo docker volume create data": "deny",
            "docker run -d --label harness.until=2027-01-01 postgres": None,
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(decision(command), expected)

    def test_overnight(self):
        question = {"tool_name": "AskUserQuestion", "tool_input": {}}
        h.OVERNIGHT.unlink(missing_ok=True)
        self.assertIsNone(h.check_tool(question))
        h.write_json(h.OVERNIGHT, {"until": (h.now() + dt.timedelta(hours=1)).isoformat()})
        self.assertEqual(h.check_tool(question)[0], "deny")
        h.write_json(h.OVERNIGHT, {"until": (h.now() - dt.timedelta(hours=1)).isoformat()})
        self.assertIsNone(h.check_tool(question))


class Watchdog(unittest.TestCase):
    def setUp(self):
        for f in h.SESSIONS.glob("*.json"):
            f.unlink()
        h.ATTEMPTS.unlink(missing_ok=True)
        h.write_json(h.OVERNIGHT, {"until": (h.now() + dt.timedelta(hours=1)).isoformat()})
        self.transcript = h.ROOT / "t.jsonl"
        self.transcript.parent.mkdir(parents=True, exist_ok=True)
        self.transcript.write_text("x")

    def add(self, sid, pid, start):
        h.write_json(h.session_file(sid), {"id": sid, "pid": pid, "start": start,
                                           "cwd": str(h.ROOT), "transcript": str(self.transcript)})

    def test_reopens_only_dead_sessions(self):
        self.add("alive", os.getpid(), h.proc_start(os.getpid()))
        self.add("dead", os.getpid(), "1")
        calls = []
        self.assertEqual(h.watchdog(launcher=lambda s: calls.append(s["id"]) or True), ["dead"])
        self.assertEqual(calls, ["dead"])
        self.assertTrue(h.session_file("dead").exists())

    def test_off_stale_and_retry_limit(self):
        self.add("dead", 1, "x")
        h.OVERNIGHT.unlink()
        self.assertEqual(h.watchdog(launcher=lambda s: True), [])
        h.write_json(h.OVERNIGHT, {"until": (h.now() + dt.timedelta(hours=1)).isoformat()})
        for _ in range(h.MAX_REOPENS):
            self.assertEqual(h.watchdog(launcher=lambda s: False), [])
        self.assertEqual(h.watchdog(launcher=lambda s: True), [])
        h.ATTEMPTS.unlink()
        os.utime(self.transcript, (1, 1))
        self.assertEqual(h.watchdog(launcher=lambda s: True), [])


class Rotation(unittest.TestCase):
    def account(self, name, percent, active=False, resets="2099-01-01T00:00:00+00:00"):
        return {"id": name, "label": name, "signedIn": True, "active": active,
                "limits": [{"percent": 0.01, "resetsAt": resets}, {"percent": percent / 100, "resetsAt": resets}]}

    def pick(self, *accounts):
        action, acct = h.pick_account({"threshold": 95, "accounts": list(accounts)})
        return action, acct and acct["id"]

    def test_pick(self):
        a, b = self.account("a", 96, True), self.account("b", 10)
        self.assertEqual(self.pick(a, b), ("switch", "b"))
        self.assertEqual(self.pick(self.account("a", 50, True), b), ("keep", "a"))
        self.assertEqual(self.pick(a, self.account("b", 99)), ("exhausted", "a"))
        self.assertEqual(self.pick(a), ("single", "a"))
        new = dict(self.account("n", 0), limits=[])
        self.assertEqual(self.pick(a, new), ("switch", "n"))
        old = "2000-01-01T00:00:00+00:00"
        self.assertEqual(self.pick(self.account("a", 99, True, old), b), ("keep", "a"))


class SecondAccount(unittest.TestCase):
    def test_choose_remembers_switch(self):
        def fake(home):
            percent = 0.99 if home == h.CODEX_MAIN else 0.1
            return [{"percent": percent, "resetsAt": "2099-01-01T00:00:00+00:00"}]

        (h.CODEX_EXTRA / "side").mkdir(exist_ok=True)
        with mock.patch.object(h, "codex_limits", fake), mock.patch.object(h, "jwt_email", lambda home: str(home)):
            code, acct, _ = h.choose(dry_run=True)
            self.assertEqual((code, acct["id"]), (0, "side"))
            self.assertFalse(h.CODEX_ACTIVE.exists())
            h.choose()
            self.assertEqual([a["id"] for a in h.codex_accounts() if a["active"]], ["side"])

    def test_rejects_bad_name(self):
        self.assertEqual(h.codex_add("main"), 1)
        self.assertEqual(h.codex_add("../x"), 1)


class WorkerOrder(unittest.TestCase):
    def test_worker_and_verifier(self):
        with mock.patch.object(h.shutil, "which", lambda name: None if name == "pi" else "/usr/bin/" + name):
            for used, failed, code, engine in (
                (0.79, set(), 0, "codex"),
                (0.80, set(), 0, "codex"),
                (0.79, set(), 2, "agy"),
                (0.80, set(), 2, "claude"),
                (0.79, {"codex"}, 0, "agy"),
                (0.79, {"codex", "agy"}, 0, "claude"),
            ):
                limits = [{"percent": used, "resetsAt": "2099-01-01T00:00:00+00:00"}]
                with self.subTest(used=used, failed=failed, code=code), \
                        mock.patch.object(h, "choose", lambda: (code, {"label": "main"}, "")), \
                        mock.patch.object(h, "agy_limits", lambda: limits), \
                        mock.patch.object(h.tracker_module(), "recently_failed", failed.__contains__):
                    self.assertEqual(h.pick_engine()[0], engine)
            for used, engine in ((0.79, "agy"), (0.80, "claude")):
                limits = [{"percent": used, "resetsAt": "2099-01-01T00:00:00+00:00"}]
                with mock.patch.object(h, "agy_limits", lambda: limits):
                    self.assertEqual(h.pick_verifier()[0], engine)

    def test_worker_skips_single_codex_account_at_threshold(self):
        account = {"label": "main", "limits": [{"percent": 0.80, "resetsAt": "2099-01-01T00:00:00+00:00"}]}
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/codex" if name == "codex" else None), \
                mock.patch.object(h, "choose", return_value=(0, account, "")), \
                mock.patch.object(h, "pick_verifier", return_value=("agy", "")), \
                mock.patch.object(h.tracker_module(), "recently_failed", return_value=False):
            self.assertEqual(h.pick_engine()[0], "agy")


    def test_scout_has_no_provider_fallback(self):
        tracker = h.tracker_module()
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: None if name == "copilot" else "/usr/bin/" + name), \
                mock.patch.object(tracker, "recently_failed", return_value=False), \
                mock.patch.object(h, "ledger_rows", return_value=[]):
            selection = h.route_provider("scout", use_history=False)
            self.assertEqual((selection["provider"], selection["eligible"]), (None, []))
            self.assertIn("copilot", selection["reason"])
            with self.assertRaises(ValueError):
                h.route_provider("scout", step={"provider": "claude"}, use_history=False)
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
                mock.patch.object(tracker, "recently_failed", return_value=False), \
                mock.patch.object(h, "ledger_rows", return_value=[]):
            selection = h.route_provider("scout", use_history=False)
            self.assertEqual([entry["provider"] for entry in selection["eligible"]], ["copilot"])

    def test_worker_always_prefers_pi(self):
        tracker = h.tracker_module()
        rows = ([{"role": "worker", "worker_model": h.PI_MODEL, "first_pass": "false"} for _ in range(20)]
                + [{"role": "worker", "worker_model": "gpt-6.2-sol", "first_pass": "true"} for _ in range(20)])
        account = {"home": "/acct", "label": "main"}
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
                mock.patch.object(tracker, "recently_failed", return_value=False), \
                mock.patch.object(tracker, "stalled", return_value=False), \
                mock.patch.object(h, "ledger_rows", return_value=rows), \
                mock.patch.object(h, "choose", return_value=(0, account, "")):
            for lane in ("fast", "complex", "critical"):
                with self.subTest(lane=lane):
                    self.assertEqual(h.route_provider("worker", task={"lane": lane})["provider"], "pi")
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
                mock.patch.object(tracker, "recently_failed", return_value=False), \
                mock.patch.object(tracker, "stalled", return_value=True), \
                mock.patch.object(h, "ledger_rows", return_value=[]), \
                mock.patch.object(h, "choose", return_value=(0, account, "")):
            self.assertEqual(h.route_provider("worker", task={"lane": "complex"})["provider"], "codex")

    def test_route_provider_counts_pi_failures_across_models(self):
        tracker = h.tracker_module()
        folder = tempfile.mkdtemp()
        clock = iter(range(1000, 2000))
        account = {"home": "/acct", "label": "main"}
        with mock.patch.object(tracker, "RUNS", Path(folder)), \
                mock.patch.object(tracker.time, "time", side_effect=lambda: next(clock)), \
                mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
                mock.patch.object(h, "agy_limits", return_value=[]), \
                mock.patch.object(h, "ledger_rows", return_value=[]), \
                mock.patch.object(h, "choose", return_value=(0, account, "")):
            tracker.record_failure("pi", "")
            tracker.record_failure("pi", "")
            tracker.record_failure("pi", h.PI_MODEL)
            self.assertEqual(h.route_provider("worker")["provider"], "codex")
            tracker.save({"id": "pi-done", "engine": "flash", "model": h.PI_MODEL, "start": 1,
                          "end": next(clock), "ok": True})
            self.assertEqual(h.route_provider("worker")["provider"], "pi")
            for _ in range(3):
                tracker.record_failure("pi", "")
            self.assertEqual(h.route_provider("worker")["provider"], "codex")

    def test_pi_needs_three_consecutive_failures(self):
        tracker = h.tracker_module()
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
                mock.patch.object(tracker, "failure_streak", return_value=2), \
                mock.patch.object(h, "choose") as choose:
            self.assertEqual(h.pick_engine(), ("pi", h.PI_MODEL))
            choose.assert_not_called()
        with mock.patch.object(h.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
                mock.patch.object(tracker, "failure_streak", return_value=3), \
                mock.patch.object(tracker, "recently_failed", return_value=False), \
                mock.patch.object(h, "choose", return_value=(0, {"label": "main"}, "")):
            self.assertEqual(h.pick_engine()[0], "codex")

    def test_pi_refuses_other_models_and_auto(self):
        tracker = h.tracker_module()
        with mock.patch.object(tracker, "run_external") as run_external, mock.patch("sys.stderr"):
            for argv in (["-p", "--model", "teamorouter/deepseek-v4.1-flash-1214", "edit"],
                         ["-p", "--auto", "--model", h.PI_MODEL, "edit"],
                         ["run", "--model", h.PI_MODEL, "edit"],
                         ["--no-session", "--model", h.PI_MODEL, "edit"]):
                with self.subTest(argv=argv):
                    self.assertEqual(h.main(["pi", *argv]), 1)
            run_external.assert_not_called()

    def test_pi_order_and_failure_tracking(self):
        tracker = h.tracker_module()
        command = ["pi", "-p", "--no-session", "-na", "--model", h.PI_MODEL, "edit"]
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(tracker, "RUNS", Path(folder)), \
                mock.patch.object(tracker, "report_comments"), \
                mock.patch.object(h.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(h, "choose", return_value=(0, {"label": "main"}, "")):
            self.assertEqual(h.pick_engine(), ("pi", h.PI_MODEL))
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(h.main(["worker"]), 0)
                self.assertEqual(output.getvalue(), "pi\n")
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(h.main(["worker", "--model"]), 0)
                self.assertEqual(output.getvalue(), h.PI_MODEL + "\n")
            with mock.patch.object(tracker.subprocess, "Popen") as popen:
                popen.return_value.stderr = io.BytesIO()
                popen.return_value.wait.return_value = 1
                self.assertEqual(h.main(["pi", *command[1:]]), 1)
                popen.assert_called_once_with(command, env=None, stderr=tracker.subprocess.PIPE)
            self.assertEqual(h.pick_engine()[0], "pi")
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(h.main(["worker", "--model"]), 0)
                self.assertEqual(output.getvalue(), h.PI_MODEL + "\n")
            for _ in range(2):
                self.assertEqual(h.main(["pi", "failed", "pi"]), 0)
            self.assertEqual(h.pick_engine()[0], "codex")
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(h.main(["worker", "--model"]), 0)
                self.assertEqual(output.getvalue(), "")
            self.assertEqual(h.main(["pi", "failed", h.PI_MODEL]), 0)
            self.assertEqual(h.pick_engine()[0], "codex")
            with mock.patch.object(tracker.time, "time", return_value=tracker.time.time() + 1801):
                self.assertEqual(h.pick_engine(), ("pi", h.PI_MODEL))
                self.assertEqual(h.main(["pi", "failed", "pi"]), 0)
                self.assertEqual(h.pick_engine()[0], "pi")
                for _ in range(2):
                    self.assertEqual(h.main(["pi", "failed", "pi"]), 0)
                self.assertEqual(h.pick_engine()[0], "codex")

    def test_legacy_opencode_records_do_not_block_pi(self):
        tracker = h.tracker_module()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(tracker, "RUNS", Path(folder)), \
                mock.patch.object(h.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(h, "choose", return_value=(0, {"label": "main"}, "")):
            now = tracker.time.time()
            tracker.save({"id": "opencode-1", "role": "worker", "engine": "teamorouter/deepseek-v4.1-flash-1214",
                          "model": "teamorouter/deepseek-v4.1-flash-1214", "start": now, "end": now,
                          "ok": False, "last": ""})
            tracker.save({"id": "opencode-2", "role": "worker", "engine": "opencode", "model": "",
                          "start": now, "end": now, "ok": False, "last": ""})
            tracker.save({"id": "pi-old", "role": "worker", "engine": h.PI_MODEL, "model": h.PI_MODEL,
                          "start": now - 1900, "end": now - 1801, "ok": False, "last": ""})
            self.assertTrue(tracker.recently_failed("opencode"))
            self.assertFalse(tracker.recently_failed("pi"))
            self.assertEqual(h.pick_engine(), ("pi", h.PI_MODEL))


class HeadlessAgent(unittest.TestCase):
    def test_print_forms(self):
        for command in (
            "pi -p text", "pi --print text", "pi --print=text",
            "harness pi -p --no-session -na --model " + h.PI_MODEL + " text",
            "python3 /path/to/harness.py pi --print text", "env FOO=bar pi -p text", "bash -lc 'pi -p text'",
            "opencode run text", "harness opencode run -m model text", "opencode2 run text",
            "codex exec text", "agy -p text",
        ):
            with self.subTest(command=command):
                self.assertTrue(h.headless_agent(command))
        for command in (
            "pi", "pi text", "pi -c", "pi --model " + h.PI_MODEL, "pi --session-id x",
            "echo 'pi -p text'", "cat <<'EOF'\npi -p text\nEOF", "harness pi failed pi",
            "harness codex list", "grep pi file",
        ):
            with self.subTest(command=command):
                self.assertFalse(h.headless_agent(command))


class Tracker(unittest.TestCase):
    def test_runs(self):
        t = h.tracker_module()
        t.agent_start({"agent_id": "a1", "agent_type": "scout"})
        t.agent_tool({"agent_id": "a1", "tool_name": "Read", "tool_input": {"file_path": "/x.py"}})
        self.assertEqual((t.listing()[0]["status"], t.listing()[0]["last"]), ("running", "Read /x.py"))
        t.agent_stop({"agent_id": "a1"})
        t.agent_stop({"agent_id": "unknown"})
        self.assertEqual([r["status"] for r in t.listing()], ["done"])
        self.assertEqual(t.run_external("agy", ["false", "--model", "m"]), 1)
        self.assertEqual({(r["engine"], r["status"]) for r in t.listing()}, {("claude", "done"), ("m", "failed")})


class Gate(unittest.TestCase):
    def check(self, engine, path, lines, session="s", **extra):
        event = {"session_id": session, "tool_name": "Write",
                 "tool_input": {"file_path": path, "content": "x\n" * lines}, **extra}
        h.enforce_module().mark(session)
        with mock.patch.object(h, "pick_engine", lambda: (engine, "r")):
            verdict = h.check_tool(event)
        return verdict[0] if verdict else None

    def test_gate(self):
        repo = "/nonexistent/repo/"
        self.assertIsNone(self.check("agy", repo + "a.py", 20))
        self.assertIsNone(self.check("agy", repo + "b.py", 10))
        self.assertEqual(self.check("agy", repo + "c.py", 1), "deny")   # third file
        self.assertEqual(self.check("codex", repo + "a.py", 40), "deny")  # too many lines
        self.assertIsNone(self.check("claude", repo + "c.py", 500))       # everyone else is out
        self.assertIsNone(self.check("agy", repo + "c.py", 500, agent_id="w1"))
        self.assertIsNone(self.check("agy", repo + "README.md", 500))
        self.assertIsNone(self.check("agy", "/tmp/x.py", 500))
        h.gate_module().reset({"session_id": "s"})
        self.assertIsNone(self.check("agy", repo + "c.py", 30))
        self.assertEqual(decision("harness gate off"), "deny")
        self.assertIsNone(decision("harness gate status"))


class Delegation(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        self.engine = mock.patch.object(h, "pick_engine", return_value=("codex", "r")).start()
        self.verifier = mock.patch.object(h, "pick_verifier", return_value=("agy", "r")).start()
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        root = h.Path(state.name)
        mock.patch.object(h, "STATE", root).start()
        mock.patch.object(h.gate_module(), "OFF", root / "gate-off").start()
        mock.patch.object(h.tracker_module(), "RUNS", root / "runs").start()
        h.enforce_module().mark("delegation")

    def call(self, tool, args, **extra):
        return h.check_tool({"session_id": "delegation", "cwd": "/project",
                             "tool_name": tool, "tool_input": args, **extra})

    def bash(self, command, **extra):
        return self.call("Bash", {"command": command}, **extra)

    def agent(self, role, **extra):
        return self.call("Agent", {"subagent_type": role}, **extra)

    def test_bash_writes(self):
        for command in (
            "echo x >file.py", "echo x >> 'file name.ts'", "echo x | tee -a file.py",
            "sed -i.bak s/a/b/ file.py", "perl -pi -e 's/a/b/' file.py",
            "python3 -c \"from pathlib import Path; Path('file.py').write_text('x')\"",
            "python -c \"open('file.py', mode='a').write('x')\"",
            "node -e \"require('fs').writeFileSync('file.js', 'x')\"",
            "python <<'PY'\nopen('file.py', 'w').write('x')\nPY",
            "node <<'JS'\nfs.writeFile('file.js', 'x', callback)\nJS",
            "cd /project/src && echo x > file.py",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_bash_allows(self):
        for command in (
            "cat file.py", "python -m unittest test_harness -q", "git diff",
            "black file.py", "harness codex exec -s workspace-write -m gpt-6.2-sol",
            "codex exec 'edit file.py'", "echo '>' file.py",
            "python -c \"open('file.py', 'r').read()\"",
            "echo x > ~/.claude/local.py", "echo x > /tmp/local.py",
            "echo x > $TMPDIR/local.py", "echo x > /dev/local.py",
            "cat >/tmp/packet.py <<'EOF'\nopen('file.py','w')\nEOF",
            "cat > packet.md <<'EOF'\ntee file.py\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.bash(command))
        with mock.patch.dict(os.environ, {"TMPDIR": "/scratch"}):
            self.assertIsNone(self.bash("echo x > /scratch/local.py"))
        with mock.patch.object(tempfile, "gettempdir", return_value="/scratch"):
            self.assertIsNone(self.bash("echo x > /scratch/local.py"))
        self.assertIsNone(self.bash("echo x > file.py", agent_id="scout"))
        self.engine.return_value = ("claude", "r")
        self.assertIsNone(self.bash("echo x > file.py"))

    def test_shell_variable_paths(self):
        for command in (
            "S=/tmp/x/scratchpad; mkdir -p $S/t; cat > $S/t/run.sh <<'E'\necho x\nE",
            'export S="/tmp/x/scratchpad"; cat > "${S}/run.sh"',
            'S=/tmp/x/scratchpad; cd "$S"; echo x > run.sh',
            "echo x > ${HARNESS_UNKNOWN_PATH}/run.sh",
            "cd $HARNESS_UNKNOWN_PATH; echo x > run.sh",
            "echo x > $(choose_dir)/run.sh",
            "cd $(choose_dir); echo x > run.sh",
            "echo x > `choose_dir`/run.sh",
            "cd `choose_dir`; echo x > run.sh",
            "echo x > ~/.cache/tools/run.sh",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.bash(command))
        for command in (
            "W=/project; cd $W; echo x > one.sh",
            'export W=/project; echo x > "${W}/one.sh"',
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_inline_python_syntax_warning(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), warnings.catch_warnings():
            warnings.simplefilter("always", SyntaxWarning)
            verdict = self.bash("python <<'PY'\nif 1 is 1: pass\nopen('file.py', 'w')\nPY")
        self.assertEqual(verdict[0], "deny")
        self.assertEqual(stderr.getvalue(), "")

    def test_inline_interpreter_paths(self):
        for command in (
            "python3 - <<'E'\np='frontend/app/x.css'; s=open(p).read(); open(p,'w').write(s)\nE",
            "python3 -c \"from pathlib import Path; p=Path('src'); (p / 'x.py').write_text('x')\"",
            "python3 -c \"p=Path('x.py'); open(file=p, mode='a').write('x')\"",
            "node -e \"const p='a.js'; fs.writeFile(p, 'x', callback)\"",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")

    def test_shell_data_and_option_arguments(self):
        for command in (
            "echo ok # > file.py",
            "echo ok \\\n# > file.py",
            "cat <<\\EOF\ntee file.py\nEOF",
            "cat > packet.md <<'END-SPEC'\necho x > file.py\nEND-SPEC",
            "[[ a > b.py ]]",
            "sed -e '-i' a.py",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.bash(command))

    def test_shell_write_variants(self):
        for command in (
            "bash <<'END-SPEC'\necho x > file.py\nEND-SPEC",
            "sh <<\\EOF\ntee file.py\nEOF",
            "zsh <<EOF\necho x > file.py\nEOF",
            "bash -lc 'echo x > file.py'",
            "echo x >| file.py",
            "echo x > file.\\\npy",
            "cat <<'EOF'\npacket\\\nEOF\necho x > file.py",
            "sed -Ei 's/a/b/' file.py",
            "sed -ri 's/a/b/' file.py",
            "perl -api -e 's/a/b/' file.py",
            "(cd /tmp); echo x > file.py",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command)[0], "deny")
        self.assertIsNone(self.bash("(cd /tmp && echo x > file.py)"))
        with mock.patch.dict(os.environ, {"TMPDIR": "/scratch"}):
            for var in ("$TMPDIR", "$" "{TMPDIR}"):
                with self.subTest(var=var):
                    self.assertEqual(self.bash(f"echo x > {var}/../file.py")[0], "deny")
                    self.assertIsNone(self.bash(f"echo x > {var}/dir/../file.py"))

    def test_delegation_deny_overrides_bash_ask(self):
        self.assertEqual(self.bash("git push")[0], "ask")
        verdict = self.bash("echo x > app.py && git push")
        self.assertEqual(verdict[0], "deny")
        self.assertIn("harness codex exec -s workspace-write -m gpt-6.2-sol", verdict[1])

    def test_agent_roles(self):
        for role in ("general-purpose", "claude", None, "", "pstack:poteto-agent", "worker"):
            with self.subTest(role=role):
                self.assertIn("harness codex exec -s workspace-write -m gpt-6.2-sol", self.agent(role)[1])
        for role in ("reviewer", "verifier", "researcher"):
            with self.subTest(role=role):
                self.assertIn("harness agy", self.agent(role, agent_id="parent")[1])
        for role in ("scout", "arch", "planner", "Explore", "other"):
            self.assertIsNone(self.agent(role))
        self.engine.return_value = ("agy", "r")
        self.assertIn("--model gemini-helium-high", self.agent("worker")[1])
        self.assertIn("--model gemini-helium-high", self.bash("echo x > file.py")[1])
        self.engine.return_value = self.verifier.return_value = ("claude", "r")
        self.assertIsNone(self.agent("worker"))
        self.assertIsNone(self.agent("verifier"))

    @mock.patch.dict(os.environ, HERDR_ENV="1")
    def test_herdr_unparseable_shell_preserves_git_push_confirmation(self):
        command = "git push && echo $(echo a # don't)"
        event = {"session_id": "delegation", "cwd": "/project",
                 "tool_name": "Bash", "tool_input": {"command": command}}
        with mock.patch("sys.stdin", io.StringIO(json.dumps(event))), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(h.hook("pretool"), 0)
        self.assertEqual(json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecision"], "ask")

    @mock.patch.dict(os.environ, HERDR_ENV="1")
    def test_herdr_delegation(self):
        self.check_herdr_delegation()

    @mock.patch.dict(os.environ, HC_TERMINAL_ID="t1")
    def test_herdr_app_delegation(self):
        self.check_herdr_delegation()

    def check_herdr_delegation(self):
        guidance = f"`{h.pane_command()}`"
        self.assertEqual("<report>" in guidance, h.herdr_backend() == "herdr")
        for tool in ("Agent", "Task"):
            for role in (*h.HERDR_ROLES, "general-purpose", "Explore", "web-fetch", "pstack:poteto-agent", None):
                with self.subTest(tool=tool, role=role):
                    decision, reason = self.call(tool, {} if role is None else {"subagent_type": role})
                    self.assertEqual(decision, "deny")
                    self.assertIn(guidance, reason)
            with mock.patch.dict(os.environ, HARNESS_ROLE="worker"):
                self.assertEqual(self.call(tool, {"subagent_type": "Explore"})[0], "deny")
        for command in (
            "agy -p text", "agy --print text", "agy --prompt=text", "harness agy -p text",
            "opencode run text", "harness opencode run -m model text", "opencode2 run text",
            "codex exec text", "harness codex exec text", "env FOO=bar agy -p text",
            "codex e text", "python3 /path/to/harness.py agy -p text",
            "python3 /path/to/harness.py codex exec text",
            "pi -p text", "pi --print text", "harness pi -p --no-session -na --model " + h.PI_MODEL + " text",
            "python3 /path/to/harness.py pi -p text", "env PI_NO_TMUX=1 pi --print text",
            "echo ok && (FOO=bar /usr/bin/codex exec text)", "bash -lc 'codex exec text'",
            "bash -lc 'pi -p text'",
        ):
            with self.subTest(command=command):
                self.assertIn(guidance, self.bash(command)[1])
                self.assertIsNone(self.bash(command, agent_id="parent"))
        for command in (
            "echo 'agy -p text'", "echo ';' codex exec", "grep agy file", "agy --help",
            "harness codex list", "cat <<'END-TEXT' >packet.md\nagy -p text\nEND-TEXT",
            "python3 /path/to/other.py codex exec text", "python3 /path/to/harness.py codex list",
            "cat <<\\EOF\ncodex exec text\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.bash(command))
        command = "agy -p text; git commit --no-verify"
        self.assertEqual(self.bash(command), h.check_bash(command))
        self.assertEqual(self.agent("arch", agent_id="parent")[0], "deny")
        with mock.patch.dict(os.environ, HARNESS_ROLE="worker"):
            self.assertIsNone(self.bash("codex exec text"))
        h.gate_module().OFF.touch()
        self.assertIsNone(self.agent("worker"))
        self.assertIsNone(self.bash("codex exec text"))

    def test_search_goes_to_agy(self):
        tools = ("WebSearch", "mcp__x__firecrawl_search", "mcp__x__firecrawl_gov_search", "mcp__exa__web_search_exa")
        for tool in tools:
            with self.subTest(tool=tool):
                decision, reason = self.call(tool, {"query": "q"})
                self.assertEqual(decision, "deny")
                self.assertIn("harness agy -p", reason)
                self.assertIn("--model gemini-helium-medium", reason)
                self.assertEqual(self.call(tool, {}, agent_id="a")[0], "deny")
        with mock.patch.dict(os.environ, HC_TERMINAL_ID="t1"):
            self.assertIn("herdr_role.py researcher", self.call("WebSearch", {})[1])
        with mock.patch.dict(os.environ, HARNESS_ROLE="researcher"):
            self.assertIsNone(self.call("WebSearch", {}))
        for tool in ("WebFetch", "Grep", "ToolSearch", "mcp__x__firecrawl_scrape", "mcp__pubmed__search_articles"):
            self.assertIsNone(self.call(tool, {}))
        self.verifier.return_value = ("claude", "r")
        self.assertIsNone(self.call("WebSearch", {}))
        self.verifier.return_value = ("agy", "r")
        tracker = h.tracker_module()
        tracker.save({"id": "agy-failed", "end": tracker.time.time() - 5, "ok": False})
        self.assertIsNone(self.call("WebSearch", {}))

    def test_gate_suggests_pi_print_command(self):
        self.engine.return_value = ("pi", h.PI_MODEL)
        for verdict in (self.agent("worker"), self.bash("echo x > file.py")):
            self.assertEqual(verdict[0], "deny")
            self.assertIn(f'harness pi -p --no-session -na --model {h.PI_MODEL} "$(cat "$PACKET")" < /dev/null',
                          verdict[1])
        self.assertIn("pi", verdict[1])

    def test_fallback_uses_latest_finished_run_per_engine(self):
        tracker = h.tracker_module()
        now = tracker.time.time()
        tracker.save({"id": "codex-old", "end": now - 1801, "ok": False})
        self.assertEqual(self.agent("worker")[0], "deny")
        tracker.save({"id": "codex-failed", "engine": "gpt-6.2-sol", "end": now - 10, "ok": False})
        tracker.save({"id": "codex-running", "end": None, "ok": None})
        self.assertIsNone(self.agent("worker"))
        self.assertEqual(self.agent("reviewer")[0], "deny")
        tracker.save({"id": "agy-failed", "end": now - 5, "ok": False})
        self.assertIsNone(self.agent("reviewer"))
        tracker.save({"id": "codex-success", "end": now - 1, "ok": True})
        self.assertEqual(self.agent("worker")[0], "deny")

    def test_pretool_hook_dispatch(self):
        for tool, args in (("Bash", {"command": "echo x > file.py"}),
                           ("Agent", {"subagent_type": "worker"})):
            event = {"session_id": "delegation", "cwd": "/project",
                     "tool_name": tool, "tool_input": args}
            with self.subTest(tool=tool), mock.patch("sys.stdin", io.StringIO(json.dumps(event))), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(h.hook("pretool"), 0)
                result = json.loads(output.getvalue())["hookSpecificOutput"]
                self.assertEqual(result["permissionDecision"], "deny")

    def test_off_and_fail_open(self):
        with mock.patch("builtins.print"):
            self.assertEqual(h.main(["gate", "off"]), 0)
        self.assertIsNone(self.bash("echo x > file.py"))
        self.assertIsNone(self.agent("worker"))
        self.assertIsNone(self.agent("reviewer"))
        with mock.patch("builtins.print"):
            self.assertEqual(h.main(["gate", "on"]), 0)
        self.engine.side_effect = RuntimeError
        self.assertIsNone(self.bash("echo x > file.py"))
        self.assertIsNone(self.agent("worker"))
        with mock.patch.object(h.tracker_module(), "recently_failed", side_effect=RuntimeError):
            self.assertIsNone(self.agent("reviewer"))


class Enforce(unittest.TestCase):
    def call(self, tool, args=None, **extra):
        verdict = h.check_tool({"session_id": "e", "tool_name": tool, "tool_input": args or {}, **extra})
        return verdict[0] if verdict else None

    def test_flow_first(self):
        e = h.enforce_module()
        self.assertEqual(self.call("Read"), "deny")
        self.assertIsNone(self.call("Read", agent_id="a"))
        self.assertTrue(e.on_stop({"session_id": "e"}))
        self.assertIsNone(e.on_stop({"session_id": "e", "stop_hook_active": True}))
        self.assertIsNone(self.call("Skill", {"skill": "flow"}))
        self.assertIsNone(self.call("Read"))
        self.assertIsNone(e.on_stop({"session_id": "e"}))
        e.on_session_start({"session_id": "e", "source": "compact"})
        self.assertEqual(self.call("Read"), "deny")

    @mock.patch.dict(os.environ, HC_TERMINAL_ID="t1")
    def test_herdr_doc_before_pane(self):
        e = h.enforce_module()
        doc = h.Path(tempfile.mkdtemp()) / "flow" / "references" / "herdr.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("one")
        role = {"command": "cd /x && python3 ~/.claude/harness/herdr_role.py worker p r", "run_in_background": True}
        prompt = {"session_id": "e", "prompt": "tiếp tục"}
        with mock.patch.object(e, "HERDR_DOC", doc):
            e.mark("e")
            self.assertEqual(e.on_prompt(prompt), e.HERDR_REMINDER)
            self.assertEqual(self.call("Bash", role), "deny")
            self.assertEqual(self.call("Bash", {**role, "command": f"cat {doc}; {role['command']}"}), "deny")
            self.assertIsNone(self.call("Read", {"file_path": str(doc), "limit": 5}))
            self.assertEqual(self.call("Bash", role), "deny")
            for tool, args in (("Read", {"file_path": str(doc)}), ("Bash", {"command": f"cat {doc}"})):
                with self.subTest(tool=tool):
                    self.assertIsNone(self.call(tool, args))
                    self.assertIsNone(self.call("Bash", role))
                    self.assertIsNone(e.on_prompt(prompt))
                    self.assertIsNone(self.call("Bash", {"command": role["command"]}))
                    with mock.patch.dict(os.environ, HERDR_ENV="1"):
                        self.assertEqual(self.call("Bash", {"command": role["command"]}), "deny")
                    os.utime(doc, (1, ord(tool[0])))
                    self.assertEqual(self.call("Bash", role), "deny")
            self.assertIsNone(self.call("Read", {"file_path": str(doc)}))
            e.on_session_start({"session_id": "e", "source": "compact"})
            e.mark("e")
            self.assertEqual(self.call("Bash", role), "deny")
            self.assertIsNone(self.call("Bash", {"command": "grep x herdr_role.py; ls"}))
            with mock.patch.dict(os.environ, HC_TERMINAL_ID=""):
                self.assertIsNone(e.on_prompt(prompt))
        e.marker("e").unlink()

    def test_terminal_messages_keep_the_size_count(self):
        counter = h.gate_module().counter("e")
        for prompt, kept in (('<hc from="t3 reviewer">ok</hc>', True), ("sửa tiếp", False)):
            with self.subTest(prompt=prompt):
                h.write_json(counter, {"a.py": 5})
                with mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": "e", "prompt": prompt}))), \
                        mock.patch("sys.stdout", new_callable=io.StringIO):
                    h.hook("prompt")
                self.assertEqual(counter.exists(), kept)

    @mock.patch.dict(os.environ, HERDR_ENV="1", HARNESS_ROLE="worker")
    def test_pane_skips_flow(self):
        e = h.enforce_module()
        event = {"session_id": "pane", "prompt": "/flow"}
        self.assertIsNone(e.on_prompt(event))
        self.assertIsNone(e.on_stop(event))
        self.assertIsNone(e.check_flow({**event, "tool_name": "Skill", "tool_input": {"skill": "flow"}}))
        self.assertFalse(e.marker("pane").exists())
        self.assertIsNone(self.call("Read"))
        self.assertIsNone(self.call("Bash", {"command": "codex exec text"}))
        self.assertEqual(self.call("Bash", {"command": "git commit --no-verify"}), "deny")
        self.assertEqual(self.call("Write", {"file_path": "/nonexistent/repo/a.py", "content": "# why"}), "deny")

    def test_comments(self):
        e = h.enforce_module()
        self.assertEqual(e.added("", "x = 1  # one\n", ".py"), ["# one"])
        self.assertEqual(e.added("", "// hi\n/** doc\n * more\n", ".ts"), ["// hi", "/** doc", "* more"])
        for text, kind in (("u = 'http://x#y'\n", ".py"), ("#!/bin/sh\necho $#\n", ".sh"), ("i--;\n", ".js"),
                           ("x()  # noqa\n// eslint-disable-next-line\n", ".py"), ("a = b * c\n", ".c")):
            self.assertEqual(e.added("", text, kind), [], text)
        self.assertEqual(e.added("# old\n", "# old\ny = 2\n", ".py"), [])
        args = {"file_path": "/nonexistent/repo/a.py", "content": "# why\n"}
        self.assertEqual(self.call("Write", args, agent_id="w"), "deny")


class HerdrLead(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(dir=Path.home() / ".cache"))
        self.addCleanup(shutil.rmtree, self.repo)
        for name in ("app.js", "notes.md", "shot.png"):
            (self.repo / name).write_text("x")
        env = mock.patch.dict(os.environ, HC_TERMINAL_ID="t1")
        env.start()
        self.addCleanup(env.stop)
        self.lead = h.lead_module()
        original_own = self.lead.own
        ownership = mock.patch.object(self.lead, "own", side_effect=lambda path: (
            not path.is_relative_to(self.repo) and original_own(path)
        ))
        ownership.start()
        self.addCleanup(ownership.stop)

    def denied(self, tool, session="lead", **args):
        event = {"tool_name": tool, "tool_input": args, "cwd": str(self.repo), "session_id": session}
        return (self.lead.verdict(event) or (None,))[0] == "deny"

    def test_reading_project_files(self):
        for command in ("cat app.js", "cd /; cat " + str(self.repo / "app.js"), "sed -n 1,9p app.js", "rg foo", "grep -rn foo .",
                        "find . -name '*.js'", "git diff", "git -C . show HEAD", "git log -p -3", "head -5 *.js", "cat < app.js",
                        "for f in *.js; do cat $f; done", "cat app.js | head -3", "timeout 5 cat app.js", "echo hi && cat notes.md",
                        "(cat app.js)", "cat app.js 2>/dev/null", "awk '{print $1}' app.js", "S=app.js; cat $S", "bash -c 'cat app.js'",  "git diff main | head", "sed -i s/a/b/ notes.md", "echo x > notes.md",
                        "false || rg secret", "cat app.js || echo ok > /tmp/out", "rg -f /tmp/pat", "(cd /tmp && ls) && cat app.js",
                        "echo $'it\\'s'; cat app.js", "cat {app,x}.js", "head -n 2 app.js", "grep -e x app.js", "cat $(git ls-files)", "rg -tcpp main",
                        "grep -eclass app.js", "grep -edef app.js", "cat **/*.js", "fd app", "sed -ne 1,3p app.js"):
            with self.subTest(command=command):
                self.assertTrue(self.denied("Bash", command=command))

    def test_managing_commands(self):
        for command in ("git status -sb", "git log --oneline -5", "git diff --stat", "npm test 2>&1 | tail -n 5", "ls -la", "wc -l app.js", "cmp -s app.js notes.md || echo changed",
                        "{ echo GOAL; cat app.js; } > /tmp/packet.md", "(cat app.js; git diff) > /tmp/p.md", "git diff > /tmp/d.patch",
                        "for f in *.js; do cat $f; done > /tmp/p.md", "cat app.js | head -3 > /tmp/p.md", "cat /tmp/herdr-role-x/report.md",
                        "cat ~/.claude/skills/flow/references/herdr.md", "cat > /tmp/p.md <<'EOF'\ncat app.js\nEOF",
                        "hc read worker --lines 40", "git diff | wc -l", "find /tmp -maxdepth 0 -name '*.py'",
                        "npm test | grep -A 5 app.js", "npm test | awk -F : '{print $NF}'", "npm test | sed -e '$d'",
                        "npm test | grep -e '.*'", "npm test | grep -e app.js", "git diff 2>&1 >/tmp/out", "(git diff) >/tmp/out 2>&1",
                        "cd /tmp 2>&1 && rg foo", "git diff &>/tmp/out", "npm test |& rg FAIL", "git -C /tmp diff", "tail -n 2 app.js > /tmp/x",
                        "git diff --no-index /tmp/a /tmp/b", "for f in /tmp/*.md; do cat \"$f\"; done", "cat \"${TMPDIR:-/tmp}/out\"",
                        "npm test 2>/dev/null | tail -3", "npm test > /tmp/none.log && rg FAILED /tmp/none.log",
                        "fd . /tmp", "rg -g*.txt pat /tmp", "cat ~/.claude/{a,b}.json", "sed -i.bak s/a/b/ /tmp/none", "npm test 2> /tmp/err; cat /tmp/err", "git show -s HEAD", "find /tmp/none -name x", "cat ~/.claude/CLAUDE.md",
                        "bash -c 'cat app.js' > /tmp/p.md", "ps aux | grep node", "grep -q x app.js && echo yes",
                        'python3 ~/.claude/harness/herdr_role.py send scout "cat app.js"'):
            with self.subTest(command=command):
                self.assertFalse(self.denied("Bash", command=command))

    def test_tools(self):
        self.assertTrue(self.denied("Read", file_path=str(self.repo / "app.js")))
        self.assertTrue(self.denied("Grep", pattern="x"))
        self.assertTrue(self.denied("Glob", pattern="*"))
        self.assertTrue(self.denied("Edit", file_path=str(self.repo / "app.js"), old_string="x", new_string="y"))
        self.assertTrue(self.denied("Read", file_path="/tmp/shot.png"))
        self.assertFalse(self.denied("Read", file_path="/tmp/report.md"))
        self.assertFalse(self.denied("Write", file_path="/tmp/packet.md", content="x"))

    def test_image_from_the_user(self):
        shot = str(self.repo / "shot.png")
        ask = lambda prompt: self.lead.on_prompt({"prompt": prompt, "session_id": "img", "cwd": str(self.repo)})
        ask(f"sửa theo ảnh {shot} đi")
        self.assertFalse(self.denied("Read", session="img", file_path=shot))
        self.lead.attachments("img").unlink()
        ask("xem @shot.png")
        self.assertFalse(self.denied("Read", session="img", file_path=shot))
        ask(f'<hc from="t2 verifier">{self.repo}/other.png</hc>')
        self.assertFalse(self.denied("Read", session="img", file_path=shot))
        ask("tiếp đi")
        self.assertFalse(self.denied("Read", session="img", file_path=shot))
        self.assertTrue(self.denied("Read", session="other", file_path=shot))

    def test_only_the_lead_in_herdr(self):
        path = str(self.repo / "app.js")
        with mock.patch.dict(os.environ, HARNESS_ROLE="scout"):
            self.assertFalse(self.denied("Read", file_path=path))
        with mock.patch.dict(os.environ, HC_TERMINAL_ID=""):
            self.assertFalse(self.denied("Read", file_path=path))


class LedgerAndDashboard(unittest.TestCase):
    def test_ledger_and_escaping(self):
        self.assertEqual(h.ledger(["add", "worker=sol", "verdict=pass", "findings=2", "note=<script>"]), 0)
        self.assertEqual(h.ledger(["add", "oops=1"]), 1)
        rows = h.ledger_rows()
        self.assertEqual(h.summary(rows)["sol"]["findings"], 2)
        import dash
        data = dash.snapshot()
        self.assertEqual((data["app"], data["ledger"][0]["note"]), ("harness", "<script>"))
        # text from files reaches the page only through textContent
        self.assertNotIn("innerHTML", dash.PAGE.read_text())


if __name__ == "__main__":
    unittest.main()
