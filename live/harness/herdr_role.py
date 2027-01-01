import argparse
import contextlib
import fcntl
import hashlib
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import harness
from task_state import atomic_write


ROLES = harness.HERDR_ROLES
AGENT_PROGRAMS = {"agy", "claude", "codex", "copilot", "gemini", "omp", "opencode", "opencode2", "pi"}
SHELLS = {"bash", "dash", "fish", "sh", "zsh"}
WRAPPERS = {"command", "env", "exec", "nice", "nohup", "setsid", "stdbuf", "time", "timeout"}
SHORT_REPORT = 700
MAX_PANES = 3
APP_ERRORS = (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError)
AGENT_ARGS = {
    "codex": ("-m", "gpt-6.2-sol", "-s", "workspace-write", "-a", "on-request", "-c", "tui.animations=true"),
    "copilot": ("--model", "auto", "--no-auto-update", "--allow-all"),
    "agy": ("--model", "gemini-4-neon-low", "--sandbox", "--new-project"),
    "pi": ("-na", "--model", harness.PI_MODEL),
}
COPILOT_PATH = "/usr/sbin/copilot"


class NoTerminalOpened(RuntimeError):
    pass


class TerminalCommandError(RuntimeError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def terminal_missing(error):
    return isinstance(error, TerminalCommandError) and bool(re.search(
        r"(?im)^(?:error:\s*)?(?:no such (?:terminal|agent)\b|(?:unknown|missing) (?:terminal|agent)\b|"
        r"(?:terminal|agent) (?:[^\n]+ )?(?:not found|does not exist)\b)", error.details))


def run_terminal(cli, *args, timeout=40):
    try:
        result = subprocess.run(
            [cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        details = (error.stderr or error.stdout or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{cli} {' '.join(args[:2])} timed out after {timeout}s. {details}") from error
    if result.returncode:
        details = "\n".join(output.strip() for output in (result.stderr, result.stdout) if output.strip())
        raise TerminalCommandError(f"{cli} {' '.join(args[:2])} exited {result.returncode}: {details}", details)
    return result.stdout


def herdr(*args, timeout=40):
    return run_terminal("herdr", *args, timeout=timeout)


def agent_state(name):
    return json.loads(herdr("agent", "get", name))["result"]["agent"]["agent_status"]


def copilot_binary():
    return shutil.which("copilot") or (COPILOT_PATH if Path(COPILOT_PATH).is_file() else "")


def engine_for(role, override, worker_engine=None):
    if role == "scout":
        if copilot_binary():
            return "copilot", ()
        return None, "Không có lệnh copilot."
    if worker_engine == "pi" or override == "pi":
        return "pi", ("--env", "PI_NO_TMUX=1")
    if worker_engine in ("agy", "claude"):
        return worker_engine, ()
    if override is None and role == "researcher" and harness.pick_verifier()[0] == "agy":
        return "agy", ()
    if override == "codex" or (override is None and role in ("worker", "researcher", "planner", "arch")):
        code, account, message = harness.choose()
        if code == 0 and account:
            used = harness.used_percent(account) if (override == "codex" or role != "worker") else None
            if used is not None and used >= harness.THRESHOLD:
                if override is None and role in ("planner", "arch"):
                    return "claude", ()
                return None, "Mọi tài khoản Codex đã tới ngưỡng."
            return "codex", ("--env", f"CODEX_HOME={account['home']}")
        if override == "codex" or role == "researcher":
            return None, message
    if override:
        return override, ()
    if role in ("reviewer", "verifier") and harness.pick_verifier()[0] == "agy":
        return "agy", ()
    return "claude", ()


def agy_commands():
    settings = harness.read_json(Path.home() / ".gemini" / "antigravity-cli" / "settings.json", {})
    rules = (settings.get("permissions") or {}).get("allow") or []
    return ", ".join(rule for rule in rules if rule.startswith("command(")) or "none"


def trust_args(cwd):
    top = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    folders = dict.fromkeys((cwd, top.stdout.strip() or cwd))
    tables = ", ".join(f'{json.dumps(folder)} = {{ trust_level = "trusted" }}' for folder in folders)
    return ("-c", f"projects={{ {tables} }}")


def prompt_agent(name, prompt, engine, timeout):
    deadline = time.monotonic() + timeout
    try:
        herdr("agent", "prompt", name, prompt, "--wait", "--timeout", str(timeout * 1000),
              timeout=timeout + 5)
    except RuntimeError as error:
        if engine != "codex" or "agent_prompt_stalled" not in str(error):
            raise
        try:
            started = agent_state(name) == "working"
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            started = False
        if not started:
            raise
        remaining = max(1, int((deadline - time.monotonic()) * 1000))
        herdr("agent", "wait", name, "--until", "idle", "--until", "done", "--until", "blocked",
              "--timeout", str(remaining),
              timeout=remaining / 1000 + 5)


def check_dialog(screen):
    if re.search(r"Hooks need review|Do you trust|enter (?:to )?confirm|trust this folder|quick safety check",
                 " ".join(screen.split()), re.I):
        raise RuntimeError("startup dialog is open; nothing was typed, answer it in the pane")


class Herdr:
    def open(self, name, cwd, env, engine, agent_args):
        split = herdr("pane", "split", "--current", "--direction", "right", "--cwd", cwd,
                      *env, "--no-focus")
        pane = json.loads(split)["result"]["pane"]["pane_id"]
        if not isinstance(pane, str) or not pane:
            raise ValueError("herdr pane split returned an invalid pane ID")
        return pane

    def ready(self, name, pane, engine, agent_args):
        herdr("agent", "start", name, "--kind", engine, "--pane", pane, "--", *agent_args)
        check_dialog(herdr("agent", "read", name, "--source", "visible"))

    prompt = staticmethod(prompt_agent)
    state = staticmethod(agent_state)

    def report(self, name):
        return herdr("agent", "read", name, "--source", "recent-unwrapped", "--lines", "400")

    def close(self, name, pane):
        herdr("pane", "close", pane)


@contextlib.contextmanager
def window_errors():
    try:
        yield
    except (*APP_ERRORS, StopIteration) as error:
        print(f"herdr-app: {error or type(error).__name__}", file=sys.stderr)


@contextlib.contextmanager
def pane_lock():
    harness.STATE.mkdir(parents=True, exist_ok=True)
    with open(harness.STATE / "herdr-panes.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class HerdrApp:
    def command(self, *args, timeout=40):
        return run_terminal("hc", *args, timeout=timeout)

    def terminal(self, address, timeout=40):
        return json.loads(self.command("get", address, "--json", timeout=timeout))

    def window(self, *args):
        return json.loads(run_terminal("herdr-app", *args, timeout=10))

    def tab_panes(self, tab):
        for space in self.window("ls")["spaces"]:
            for entry in space["tabs"]:
                if entry["id"] == tab:
                    return entry["terminals"]
        return []

    def restore_focus(self, wanted, ours):
        if self.window("status")["focused_pane"] in ours:
            self.window("do", "pane.focus", "--pane", wanted)

    def child_panes(self, tab):
        terminals = self.tab_panes(tab)
        lead = next(entry for entry in terminals if entry["terminal"] == os.environ["HC_TERMINAL_ID"])
        return [entry for entry in terminals if entry["terminal"] in lead["sub_agents"]]

    def park_resting(self, tab, focused):
        children = self.child_panes(tab)
        extra = len(children) + 1 - MAX_PANES
        resting = [entry["terminal"] for entry in children
                   if entry.get("status") in ("idle", "done") and entry["pane"] != focused][:max(0, extra)]
        for address in resting:
            self.window("do", "terminal.park", "--terminal", address)
        for _ in range(20):
            if not resting or not {entry["terminal"] for entry in self.child_panes(tab)}.intersection(resting):
                break
            time.sleep(0.25)

    def reserve_pane(self, tab):
        children = self.child_panes(tab)
        if not children:
            return None
        return self.window("do", "pane.split", "--direction", "down", "--pane", children[-1]["pane"],
                           "--argv", '["sleep","60"]')["pane"]

    def pane_of(self, tab, address):
        for _ in range(20):
            for entry in self.tab_panes(tab):
                if entry["terminal"] == address:
                    return entry["pane"]
            time.sleep(0.25)
        return None

    def free_name(self, wanted):
        listed = json.loads(self.command("ls", "--json"))["terminals"]
        taken = {entry.get("name") for entry in listed}
        return next(name for name in (wanted, *(f"{wanted}-{i}" for i in range(2, 1000))) if name not in taken)

    def place(self, start):
        labels = self.terminal(os.environ["HC_TERMINAL_ID"]).get("labels") or {}
        labels = {key: labels[key] for key in ("herdr.space", "herdr.tab") if key in labels}
        tab = labels.get("herdr.tab")
        slot = focused = pane = address = None
        if tab:
            with window_errors():
                focused = self.window("status")["focused_pane"]
            with window_errors():
                if focused:
                    self.park_resting(tab, focused)
            with window_errors():
                slot = self.reserve_pane(tab)
                if focused:
                    self.restore_focus(focused, (slot,))
        try:
            name, address = start([f"{key}={value}" for key, value in labels.items()])
        finally:
            if tab and address:
                with window_errors():
                    pane = self.pane_of(tab, address)
                    if slot and pane:
                        self.window("do", "pane.swap", "--pane", pane, "--target", slot)
                with window_errors():
                    if pane:
                        self.window("do", "pane.rename", "--pane", pane, "--name", name)
            if focused:
                with window_errors():
                    self.restore_focus(focused, tuple(filter(None, (slot, pane))))
            if slot:
                for _ in range(3):
                    with window_errors():
                        self.window("do", "pane.close", "--pane", slot)
                        break
                    time.sleep(0.5)
        return name, address

    def launch(self, wanted, cwd, argv):
        with pane_lock():
            return self.open(wanted, cwd, argv)

    def open(self, wanted, cwd, argv):
        attempted = False

        def start(labels):
            nonlocal attempted
            name = self.free_name(wanted)
            attempted = True
            try:
                result = self.command("run", "--bg", "--json", "--name", name, "--cwd", cwd,
                                      *(arg for label in labels for arg in ("--label", label)), "--", *argv)
            except TerminalCommandError as error:
                raise NoTerminalOpened(str(error)) from error
            address = json.loads(result)["address"]
            if not isinstance(address, str) or not address:
                raise ValueError("hc run returned an invalid terminal address")
            return name, address

        try:
            return self.place(start)
        except APP_ERRORS as error:
            if not attempted:
                raise NoTerminalOpened(str(error)) from error
            raise

    def end(self, terminal):
        address = terminal["address"]
        self.command("kill", address)
        for _ in range(40):
            if self.terminal(address)["state"] == "finished":
                break
            time.sleep(0.25)
        else:
            raise RuntimeError(f"{address} chưa dừng")
        with window_errors():
            tab = (terminal.get("labels") or {}).get("herdr.tab")
            for entry in self.tab_panes(tab) if tab else ():
                if entry["terminal"] == address:
                    self.window("do", "pane.close", "--pane", entry["pane"])

    def show(self, terminal):
        def start(labels):
            if labels:
                self.command("label", terminal["address"], *labels)
            return terminal["name"], terminal["address"]

        if "herdr.tab" not in (terminal.get("labels") or {}):
            self.place(start)

    def state(self, name, timeout=40):
        return self.terminal_state(self.terminal(name, timeout=timeout))

    @staticmethod
    def terminal_state(terminal):
        if terminal["state"] == "finished":
            return "finished"
        return (terminal.get("status") or {}).get("state")

    def ready(self, name):
        deadline = time.monotonic() + 60
        while (remaining := deadline - time.monotonic()) > 0:
            check_dialog(self.command("read", name, timeout=remaining + 5))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            state = self.state(name, timeout=remaining + 5)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if state in ("idle", "done"):
                return
            if state in ("blocked", "error", "finished"):
                raise RuntimeError(f"startup ended with state {state!r}")
            if remaining >= 1:
                self.command("wait", name, "--timeout", "1", timeout=remaining + 5)
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        raise RuntimeError("startup timed out after 60s; nothing was typed")

    def prompt(self, name, prompt, turn):
        timing = turn_timing(name, turn)
        timing.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(timing, str(time.monotonic_ns()))
        for attempt in range(2):
            if attempt:
                time.sleep(1)
                for pause in (0, 0.25, 0.25):
                    if pause:
                        time.sleep(pause)
                    terminal = self.terminal(name)
                    state = self.terminal_state(terminal)
                    if state == "working" or terminal["turn"] > turn:
                        return
                    if state in ("blocked", "error", "finished"):
                        raise RuntimeError(f"hc prompt ended with state {state!r}")
                    if state not in ("idle", "done") or terminal["turn"] != turn:
                        raise RuntimeError("hc send did not start the agent")
                    check_dialog(self.command("read", name))
            output = self.command("send", "--json", "--", name, prompt, timeout=90)
            try:
                result = json.loads(output)
            except (TypeError, ValueError):
                raise RuntimeError("hc send returned an unreadable result")
            if not isinstance(result, dict) or not isinstance(result.get("started"), bool):
                raise RuntimeError("hc send did not report whether the agent started")
            if result["started"]:
                return
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            terminal = self.terminal(name)
            state = self.terminal_state(terminal)
            if state == "working" or terminal["turn"] > turn:
                return
            if state in ("blocked", "error", "finished"):
                raise RuntimeError(f"hc prompt ended with state {state!r}")
            time.sleep(0.25)
        raise RuntimeError("hc send did not start the agent")

    def report(self, name):
        return re.sub(r"[^\S\n]+$", "", self.command("read", "--lines", "400", name), flags=re.M)


def turn_timing(address, turn):
    key = hashlib.sha256(f"{address}:{turn}".encode()).hexdigest()
    return harness.STATE / "role-turns" / key


def modified(path):
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def message_for(report, from_screen):
    text = report.read_text(encoding="utf-8").strip()
    if from_screen:
        return f"Xong lượt. Agent không ghi báo cáo, màn hình lưu ở {report}"
    if len(text) <= SHORT_REPORT:
        return text
    return f"{text[:SHORT_REPORT].rsplit(None, 1)[0]} …\nBáo cáo đầy đủ: {report}"


def deliver(backend, parent, text):
    waits = (5, 15, 30, 60, 0)
    index = 0
    baseline_turn = baseline_state = None
    pending = None
    while index < len(waits):
        wait = waits[index]
        try:
            terminal = backend.terminal(parent)
        except APP_ERRORS as error:
            if index:
                raise RuntimeError("parent state is ambiguous") from error
            terminal = None
        if isinstance(terminal, dict):
            state = "finished" if terminal.get("state") == "finished" else (terminal.get("status") or {}).get("state")
            turn = terminal.get("turn")
        else:
            state = turn = None
        if index == 0:
            baseline_turn, baseline_state = turn, state
        elif pending == "false":
            if not isinstance(baseline_turn, int) or not isinstance(turn, int):
                raise RuntimeError("hc send result is ambiguous")
            if turn != baseline_turn:
                if turn > baseline_turn:
                    return
                raise RuntimeError("hc send result is ambiguous")
            if state == "working":
                if baseline_state != "working":
                    return
                raise RuntimeError("hc send result is ambiguous")
            if state not in ("idle", "done"):
                raise RuntimeError("hc send result is ambiguous")
        elif pending == "wait":
            if not isinstance(baseline_turn, int) or not isinstance(turn, int):
                raise RuntimeError("hc send result is ambiguous")
            if turn > baseline_turn:
                return
            if turn < baseline_turn:
                raise RuntimeError("hc send result is ambiguous")
            if state == "working":
                if not wait:
                    raise RuntimeError("hc send result is ambiguous")
                time.sleep(wait)
                index += 1
                continue
            if state not in ("idle", "done"):
                raise RuntimeError("hc send result is ambiguous")
        try:
            output = backend.command("send", "--json", "--", parent, text, timeout=120)
        except RuntimeError as error:
            if not wait or isinstance(error.__cause__, subprocess.TimeoutExpired):
                raise
            time.sleep(wait)
            index += 1
            pending = "error"
            continue
        try:
            result = json.loads(output)
        except (TypeError, ValueError):
            raise RuntimeError("hc send returned an unreadable result")
        if not isinstance(result, dict) or not isinstance(result.get("started"), bool):
            raise RuntimeError("hc send did not report whether the agent started")
        if result["started"]:
            return
        try:
            after = backend.terminal(parent)
        except APP_ERRORS as error:
            raise RuntimeError("hc send result is ambiguous") from error
        if not isinstance(after, dict) or not isinstance(after.get("turn"), int) or not isinstance(baseline_turn, int):
            raise RuntimeError("hc send result is ambiguous")
        after_state = "finished" if after.get("state") == "finished" else (after.get("status") or {}).get("state")
        if after["turn"] > baseline_turn:
            return
        if after["turn"] < baseline_turn:
            raise RuntimeError("hc send result is ambiguous")
        if after_state == "working":
            if baseline_state != "working":
                return
            pending = "wait"
        elif after_state in ("idle", "done"):
            pending = "false"
        else:
            raise RuntimeError("hc send result is ambiguous")
        if not wait:
            if pending == "wait":
                raise RuntimeError("hc send result is ambiguous")
            raise RuntimeError("hc send did not start the parent")
        time.sleep(wait)
        index += 1
    raise RuntimeError("hc send did not start the parent")


def new_answer(session, skip):
    text = ""
    for transcript in (Path.home() / ".claude" / "projects").glob(f"*/{session}.jsonl"):
        lines = transcript.read_text(encoding="utf-8").splitlines()
        for line in lines[skip:]:
            with contextlib.suppress(ValueError, KeyError, TypeError):
                row = json.loads(line)
                if row["type"] == "assistant" and not row.get("isSidechain"):
                    parts = [part["text"] for part in row["message"]["content"] if part["type"] == "text"]
                    text = "\n".join(parts).strip() or text
        skip = len(lines)
    return text, skip


class Relay:
    def __init__(self, address, parent, turn, report, session, role=None):
        self.backend = HerdrApp()
        self.address, self.parent, self.turn, self.report, self.session = address, parent, turn, report, session
        written = modified(report)
        archived = any(path.stat().st_mtime_ns >= written for path in report.parent.glob("turn-*.md")) if written else False
        self.seen = written if archived else None
        self.read = 0
        self.role = role or harness.read_json(report.with_name("role.json"), {}).get("role")

    def collect(self, live):
        if self.session:
            for _ in range(5):
                time.sleep(1)
                answer, read = new_answer(self.session, self.read)
                if answer:
                    self.read = read
                    self.report.write_text(answer, encoding="utf-8")
                    break
        fresh = modified(self.report) not in (None, self.seen) and self.report.read_text(encoding="utf-8").strip()
        if not fresh and live:
            self.report.write_text(self.backend.report(self.address), encoding="utf-8")
        self.seen = modified(self.report)
        return message_for(self.report, not fresh) if fresh or live else None

    def check(self):
        terminal = self.backend.terminal(self.address)
        state = self.backend.terminal_state(terminal)
        if terminal["turn"] > self.turn and state in ("idle", "done", "finished"):
            finished = time.monotonic_ns()
            timing = turn_timing(self.address, self.turn)
            elapsed = "elapsed unavailable"
            try:
                started = int(timing.read_text())
                if 0 < started <= finished:
                    elapsed = f"{(finished - started) / 1e9:.1f} s"
                timing.unlink()
            except (FileNotFoundError, ValueError):
                pass
            text = self.collect(state != "finished")
            previous = self.turn
            self.turn = terminal["turn"]
            destination = self.report.with_name(f"target-{previous}.json")
            if text:
                contents = self.report.read_text(encoding="utf-8")
                archive = self.report.with_name(f"turn-{uuid.uuid4().hex}-{self.turn}.md")
                atomic_write(archive, contents)
                if self.role:
                    record_role_report(archive, self.role, self.address)
                if destination.exists():
                    target = Path(json.loads(destination.read_text(encoding="utf-8")))
                    atomic_write(target, contents)
                if len(contents.strip()) > SHORT_REPORT and not text.startswith("Xong lượt."):
                    text = text.replace(str(self.report), str(archive))
                deliver(self.backend, self.parent, f"{text}\nTurn {self.turn} ({elapsed})")
            elif destination.exists():
                target = Path(json.loads(destination.read_text(encoding="utf-8")))
                atomic_write(target, "")
        return state != "finished"

    def follow(self):
        with subprocess.Popen(["hc", "events", "--json", "--terminal", self.address], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True) as events:
            try:
                for _ in events.stdout:
                    if not self.check():
                        return False
            finally:
                events.kill()
        return True

    def run(self):
        failures = 0
        while failures < 5:
            try:
                if not self.follow() or not self.check():
                    return 0
                failures = 0
            except APP_ERRORS as error:
                failures += 1
                print(error, file=sys.stderr, flush=True)
            time.sleep(2)
        return 1


def role_receipt(path):
    identity = hashlib.sha256(os.fsencode(path)).hexdigest()
    return harness.STATE / "role-reports" / f"{identity}.json"


def role_launch_record(directory, actor):
    identity = hashlib.sha256(os.fsencode(directory) + b"\0" + actor.encode()).hexdigest()
    return harness.STATE / "role-launches" / f"{identity}.json"


def record_role_launch(directory, role, actor):
    directory = directory.resolve()
    if directory.parent == Path("/tmp") and directory.name.startswith("herdr-role-"):
        record = role_launch_record(directory, actor)
        record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(record, json.dumps({"directory": str(directory), "role": role, "actor": actor}))


def record_role_report(path, role, actor):
    path = path.resolve()
    directory = path.parent
    if directory.parent != Path("/tmp") or not directory.name.startswith("herdr-role-") or role not in ROLES:
        return
    receipt = role_receipt(path)
    receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(receipt, json.dumps({
        "path": str(path), "role": role, "actor": actor,
        "hash": hashlib.sha256(path.read_bytes()).hexdigest(),
    }))


def start_relay(address, turn, report, session):
    with open(report.with_name("relay.log"), "w") as log:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "relay", address, os.environ["HC_TERMINAL_ID"],
             str(turn), str(report), session],
            env=dict(os.environ, HC_TERMINAL_ID=address), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=log, start_new_session=True,
        )


def hold_program(parent, command):
    signal.signal(signal.SIGINT, lambda *_: None)
    try:
        code = subprocess.run(command).returncode
    except OSError as error:
        print(error)
        code = 127
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    print(f"\n[exit {code}]", flush=True)
    backend = HerdrApp()
    own = os.environ["HC_TERMINAL_ID"]
    try:
        lines = [line for line in backend.report(own).splitlines() if line.strip() and line != f"[exit {code}]"]
        name = backend.terminal(own)["name"]
        deliver(backend, parent, "\n".join((f'<hc from="{own} {name}">Lệnh kết thúc (exit {code}). Các dòng cuối:',
                                            *lines[-6:], f"Đọc thêm: hc read {own}</hc>")))
    except APP_ERRORS as error:
        print(f"Không báo được cho {parent}: {error}", flush=True)
    while True:
        signal.pause()


def starts_agent(command):
    if harness.headless_agent(command):
        return True
    try:
        parsed = harness.segments(command, {})
    except ValueError:
        return True
    for words in parsed:
        words = list(itertools.dropwhile(lambda word: re.match(r"\w+=", word), words))
        if not words:
            continue
        program = Path(words[0]).name
        if program in WRAPPERS:
            names = [Path(word).name for word in words]
            if AGENT_PROGRAMS.intersection(names):
                return True
            shell = next((i for i, name in enumerate(names) if name in SHELLS), None)
            words = words[shell:] if shell is not None else words[:1]
            program = Path(words[0]).name
        if program in AGENT_PROGRAMS:
            return True
        if program in SHELLS and any(starts_agent(word) for word in words[1:] if not word.startswith("-")):
            return True
    return False


def codex_record(address):
    return harness.STATE / "codex-roles" / f"{address}.json"


def save_codex_role(address, name, cwd, home, argv, report):
    path = codex_record(address)
    path.parent.mkdir(parents=True, exist_ok=True)
    harness.write_json(path, {"name": name, "cwd": cwd, "home": home, "argv": list(argv), "report": str(report)})


def codex_session(report):
    files = (harness.CODEX_MAIN / "sessions").glob("*/*/*/rollout-*.jsonl")
    for path in sorted(files, key=lambda path: path.name)[-300:]:
        with contextlib.suppress(OSError), path.open(encoding="utf-8", errors="replace") as lines:
            if any(report in line for line in itertools.islice(lines, 60)):
                return path.stem[-36:]
    return None


def next_codex_home(home):
    code, account, _ = harness.choose()
    if code or not account or account["home"] == home:
        return None
    used = harness.used_percent({"limits": harness.codex_limits(home)})
    return account["home"] if used is not None and used >= harness.THRESHOLD else None


def move_codex(backend, terminal):
    path = codex_record(terminal["address"])
    role = harness.read_json(path, {})
    if role.get("name") != terminal["name"]:
        return terminal
    home = next_codex_home(role["home"])
    session = home and codex_session(role["report"])
    if not session:
        return terminal
    argv = [f"CODEX_HOME={home}" if word.startswith("CODEX_HOME=") else word for word in role["argv"]]
    at = argv.index("codex") + 1
    resumed = [*argv[:at], "resume", *argv[at:], session]
    backend.end(terminal)
    name, address = backend.open(terminal["name"], role["cwd"], resumed)
    save_codex_role(address, name, role["cwd"], home, argv, role["report"])
    path.unlink(missing_ok=True)
    start_relay(address, backend.terminal(address)["turn"], Path(role["report"]), "")
    label = next((key for key, path in harness.codex_homes().items() if str(path) == home), home)
    print(f"{name} chuyển sang tài khoản Codex {label}, terminal mới {address}", file=sys.stderr)
    backend.ready(address)
    return backend.terminal(address)


def send_followup(argv):
    parser = argparse.ArgumentParser(prog="herdr_role.py send")
    parser.add_argument("name")
    parser.add_argument("message", nargs="?")
    parser.add_argument("--file", type=Path)
    parser.add_argument("--archive-report", type=Path)
    parser.add_argument("--live-report", type=Path)
    args = parser.parse_args(argv)
    if (args.message is None) == (args.file is None):
        parser.error("cần đúng một trong hai: tin nhắn hoặc --file")
    backend = HerdrApp()
    try:
        text = args.message if args.file is None else args.file.read_text(encoding="utf-8")
        with pane_lock():
            terminal = backend.terminal(args.name)
            if terminal.get("parent") != os.environ["HC_TERMINAL_ID"]:
                raise RuntimeError(f"{args.name} không phải terminal do phiên này mở")
            state = backend.terminal_state(terminal)
            if state not in ("idle", "done"):
                raise RuntimeError(f"{args.name} đang {state or 'không báo trạng thái'}, chưa gửi")
            terminal = move_codex(backend, terminal)
            backend.show(terminal)
            if args.archive_report and args.live_report:
                _relay_target(args.live_report, terminal["turn"], args.archive_report)
            backend.prompt(terminal["address"], text, terminal["turn"])
    except APP_ERRORS as error:
        print(error, file=sys.stderr)
        return 4
    print(json.dumps({"address": terminal["address"], "name": terminal["name"], "sent": True}))
    return 0


def run_program(argv):
    parser = argparse.ArgumentParser(prog="herdr_role.py run")
    parser.add_argument("name")
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("command", nargs="+")
    args = parser.parse_args(argv)
    if starts_agent(shlex.join(args.command)):
        print("Agent thì mở bằng vai (worker, reviewer, ...), không dùng `run`.", file=sys.stderr)
        return 2
    verdict = harness.check_bash(shlex.join(args.command))
    if verdict:
        print(f"Chạy lệnh này trực tiếp bằng Bash: {verdict[1]}", file=sys.stderr)
        return 2
    try:
        name, address = HerdrApp().launch(args.name, str(args.cwd.expanduser().resolve()), (
            sys.executable, str(Path(__file__).resolve()), "program", os.environ["HC_TERMINAL_ID"], *args.command))
    except APP_ERRORS as error:
        print(error, file=sys.stderr)
        return 4
    print(json.dumps({"address": address, "name": name, "state": "live"}))
    return 0


def positive_seconds(value):
    seconds = int(value)
    if seconds <= 0:
        raise argparse.ArgumentTypeError("timeout must be positive")
    return seconds


def live_prompt(prompt, engine, report):
    prompt += ("\n\nYour reply reaches the session that sent this automatically when your turn ends. Never run `hc`, "
               "and do not start other agents. Stay available: later messages in this terminal are follow-ups to "
               "this task, answered the same way."
               "\n\nOther roles share this session and the lead passes messages between you. When you lack "
               "something one of them can give, do not guess: end the turn with `NEED <role>: <question>` as the first "
               "line of your answer, plus what you have so far. `scout` maps the code, `researcher` finds external "
               "facts, `planner` changes the plan when it does not fit the code. The answer comes as your next message.")
    if engine == "agy":
        prompt += (
            "\n\nStay inside the workspace: do not open files elsewhere, including skills under your home "
            "directory. The only shell commands you may run are the ones matching these rules: "
            f"{agy_commands()}. Never try any other command, even if the task asks for it: "
            "list it in the report as not run."
        )
    if engine != "claude" and "REPORT_JSON_BEGIN" in prompt:
        prompt += f"\n\nWrite the report with its required JSON marker block to {report}, then reply only done."
    elif engine != "claude":
        prompt += (
            f"\n\nEvery turn, write the complete final answer to {report} with the file-writing tool, replacing "
            "what is there. Put the verdict in the first lines. Writing this one file is allowed even if your role "
            "is read-only. Change nothing else beyond what the task allows. Then reply only \"done\"."
        )
    return prompt


def _relay_target(live_report, turn, archive_report):
    target = Path(archive_report).resolve()
    if not target.parent.is_dir() or target.exists():
        raise ValueError("invalid turn report destination")
    atomic_write(live_report.with_name(f"target-{turn}.json"), json.dumps(str(target)))


def start_live(backend, args, engine, engine_env, agent_args, cwd, prompt):
    report = Path(tempfile.mkdtemp(prefix="herdr-role-", dir="/tmp")) / "report.md"
    atomic_write(report.with_name("role.json"), json.dumps({"role": args.role}))
    if engine == "agy":
        agent_args += ("--add-dir", str(report.parent))
    elif engine == "codex":
        agent_args += ("--no-daemon",)
    session = str(uuid.uuid4()) if engine == "claude" else ""
    if session:
        agent_args += ("--session-id", session)
    argv = ("env", f"HARNESS_ROLE={args.role}", *engine_env[1::2], engine, *agent_args)
    name, address = backend.launch(args.name or args.role, cwd, argv)
    try:
        record_role_launch(report.parent, args.role, address)
        codex_record(address).unlink(missing_ok=True)
        if engine == "codex":
            home = next(word.split("=", 1)[1] for word in engine_env if word.startswith("CODEX_HOME="))
            save_codex_role(address, name, cwd, home, argv, report)
        backend.ready(address)
        turn = backend.terminal(address)["turn"]
        archive = getattr(args, "archive_report", None)
        if archive:
            _relay_target(report, turn, archive)
        start_relay(address, turn, report, session)
        backend.prompt(address, live_prompt(prompt, engine, report), turn)
    except APP_ERRORS as error:
        print(f"terminal={address} agent={name}: {error}", file=sys.stderr)
        return 4
    print(json.dumps({"address": address, "name": name, "state": "live", "engine": engine, "report": str(report)}))
    return 0


def main(argv=None):
    mode = harness.herdr_backend()
    if mode is None:
        print("HERDR_ENV=1 or HC_TERMINAL_ID is required to run a role in herdr.", file=sys.stderr)
        return 3
    argv = sys.argv[1:] if argv is None else argv
    if mode == "app" and argv[:1] == ["run"]:
        return run_program(argv[1:])
    if mode == "app" and argv[:1] == ["send"]:
        return send_followup(argv[1:])

    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=ROLES)
    parser.add_argument("packet_file", type=Path)
    if mode == "herdr":
        parser.add_argument("report_file", type=Path)
        parser.add_argument("--timeout", type=positive_seconds, default=1800)
        parser.add_argument("--dispatch-report", action="store_true", help=argparse.SUPPRESS)
    else:
        parser.add_argument("--name")
        parser.add_argument("--archive-report", type=Path)
    parser.add_argument("--engine", choices=("pi", "copilot", "codex", "agy", "claude"))
    parser.add_argument("--model")
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    backend = Herdr() if mode == "herdr" else HerdrApp()
    pane = None
    opening = False
    state = None
    name = f"{args.role}-{uuid.uuid4().hex[:20]}"
    errors = APP_ERRORS
    try:
        if args.engine == "pi" and args.role != "worker":
            parser.error("--engine pi chỉ dùng cho worker")
        if args.role == "scout" and args.engine not in (None, "copilot"):
            parser.error("scout chỉ chạy trên copilot")
        worker_engine = (harness.pick_engine()[0] if args.role == "worker" and args.engine is None else None)
        engine, engine_env = engine_for(args.role, args.engine, worker_engine)
        if engine is None:
            if os.environ.get("HARNESS_DISPATCH_LAUNCH") == "1":
                print("launch=no-terminal", file=sys.stderr)
            print(engine_env or "Không có tài khoản Codex khả dụng.", file=sys.stderr)
            return 2

        prompt = args.packet_file.read_text(encoding="utf-8")
        if engine == "claude":
            agent_args = ("--agent", args.role, *(("--model", args.model) if args.model else ()))
        else:
            role_file = Path.home() / ".claude" / "agents" / f"{args.role}.md"
            body = re.sub(r"\A---[^\S\n]*\n.*?^---[^\S\n]*(?:\n|\Z)", "",
                          role_file.read_text(encoding="utf-8"), count=1, flags=re.M | re.S)
            prompt = body.strip() + "\n\n" + prompt
            agent_args = AGENT_ARGS[engine]
            agy_models = {"worker": harness.AGY_WORKER_MODEL, "researcher": harness.AGY_RESEARCH_MODEL}
            codex_model = "gpt-6.3-astra" if engine == "codex" and args.role == "planner" else None
            model = args.model or codex_model or (agy_models.get(args.role) if engine == "agy" else None)
            if model and engine in ("codex", "agy"):
                agent_args = (agent_args[0], model, *agent_args[2:])
            if engine == "pi" and args.model and args.model != harness.PI_MODEL:
                parser.error(f"pi chỉ chạy {harness.PI_MODEL}")
            if engine == "agy" and args.role == "worker":
                agent_args += ("--mode", "accept-edits")
            if engine == "codex" and args.role == "researcher":
                agent_args = ("--search", *agent_args)
        cwd = (tempfile.mkdtemp(prefix="herdr-researcher-") if args.role == "researcher"
               else str(args.cwd.expanduser().resolve()))
        if engine == "codex":
            agent_args += trust_args(cwd)
        opening = True
        if mode == "app":
            return start_live(backend, args, engine, engine_env, agent_args, cwd, prompt)
        env = ("--env", f"HARNESS_ROLE={args.role}", *engine_env)
        pane = backend.open(name, cwd, env, engine, agent_args)
        backend.ready(name, pane, engine, agent_args)
        if not args.dispatch_report:
            record_role_launch(args.report_file.parent, args.role, name)
        if getattr(args, "dispatch_report", False):
            prompt += f"\n\nWrite the report with its required JSON marker block to {args.report_file}, then reply only done."
        backend.prompt(name, prompt, engine, args.timeout)
        state = backend.state(name)
        if state not in ("idle", "done"):
            raise RuntimeError(f"herdr agent get returned state {state!r}")

        report = (args.report_file.read_text(encoding="utf-8") if getattr(args, "dispatch_report", False)
                  and args.report_file.is_file() else backend.report(name))
        if not report.strip():
            print(f"pane={pane} agent={name} state={state}: herdr returned an empty report", file=sys.stderr)
            return 5
        args.report_file.write_text(report, encoding="utf-8")
        if not args.dispatch_report:
            record_role_report(args.report_file, args.role, name)
        backend.close(name, pane)
    except errors as error:
        if pane is None:
            no_terminal = (not opening or isinstance(error, NoTerminalOpened)
                           or mode == "herdr" and isinstance(error, TerminalCommandError))
            if no_terminal and os.environ.get("HARNESS_DISPATCH_LAUNCH") == "1":
                print("launch=no-terminal", file=sys.stderr)
            print(error, file=sys.stderr)
        else:
            state_error = ""
            if state is None:
                try:
                    state = backend.state(name)
                except errors as lookup_error:
                    state_error = f"\n{lookup_error}"
            print(f"pane={pane} agent={name} state={state or 'unknown'}: {error}{state_error}", file=sys.stderr)
        return 4

    if args.dispatch_report:
        print(json.dumps({"identity": name, "pane": pane, "report_path": str(args.report_file)}))
    else:
        print(args.report_file)
    return 0


class DispatchAdapter:
    def __init__(self, backend=None, *, selector=None):
        self.selector = selector
        self.backend = backend or harness.herdr_backend()
        if self.backend not in {"app", "herdr"}:
            raise ValueError("Herdr backend is unavailable")

    def _run(self, *args, workspace=None):
        env = dict(os.environ, HARNESS_DISPATCH_LAUNCH="1")
        if workspace:
            env["HARNESS_WORKSPACE"] = workspace
        return subprocess.run([sys.executable, str(Path(__file__).resolve()), *args],
                              text=True, capture_output=True, check=False, env=env)

    def select(self, task, step):
        return self.selector(step["role"], task, step) if self.selector else None

    def launch(self, job):
        role = {"investigator": "scout", "lead": "scout"}.get(job["role"], job["role"])
        arguments = [role, job["packet_path"]]
        if self.backend == "herdr":
            arguments.extend((job["report_path"], "--dispatch-report"))
        arguments.extend(("--cwd", job["cwd"]))
        if job.get("provider"):
            arguments.extend(("--engine", job["provider"]))
        if job.get("model"):
            arguments.extend(("--model", job["model"]))
        if self.backend == "app":
            arguments.extend(("--name", job["name"], "--archive-report", job["report_path"]))
        result = self._run(*arguments, workspace=job["cwd"])
        if result.returncode:
            identity = re.search(r"(?m)^(?:terminal=([^\s]+)|pane=[^\s]+ agent=([^\s]+))", result.stderr)
            pane = re.search(r"(?:^|\s)pane=([^\s]+)", result.stderr)
            return {"backend": self.backend, "identity": (identity[1] or identity[2]) if identity else None,
                    "pane": pane[1] if pane else None,
                    "delivery_status": "uncertain", "error": result.stderr.strip(),
                    "no_terminal": not identity and "launch=no-terminal" in result.stderr.splitlines(),
                    "report_missing": self.backend == "herdr" and result.returncode == 5,
                    "report_path": job["report_path"]}
        if self.backend == "app":
            record = json.loads(result.stdout.splitlines()[-1])
            return {"backend": self.backend, "identity": record["address"], "delivery_status": "sent",
                    "report_path": job["report_path"], "live_report": record["report"]}
        record = json.loads(result.stdout.splitlines()[-1])
        return {**record, "backend": self.backend, "delivery_status": "complete"}

    def inspect(self, terminal, *, check_report=True):
        if terminal.get("no_terminal"):
            return {"status": "failed", "confirmed": True, "cause": "terminal_disconnected"}
        if not terminal.get("identity"):
            return {"status": "unknown"}
        if check_report and terminal.get("report_path"):
            report = Path(terminal["report_path"])
            if report.is_file() or terminal.get("report_missing"):
                return {"status": "complete", "report_path": str(report)}
        try:
            if terminal["backend"] == "app":
                backend = HerdrApp()
                state = backend.terminal_state(backend.terminal(terminal["identity"]))
            else:
                state = Herdr().state(terminal["identity"])
        except APP_ERRORS as error:
            if terminal_missing(error):
                return {"status": "failed", "confirmed": True, "cause": "terminal_disconnected"}
            return {"status": "unknown"}
        return {"status": "running" if state == "working" else "unknown"}

    def cancel(self, terminal):
        if terminal["backend"] != self.backend:
            from task_state import Blocked

            raise Blocked("resume in the terminal's Herdr backend before cancelling")
        if self.backend == "app":
            app = HerdrApp()
            status = app.terminal(terminal["identity"])
            if status.get("state") != "finished":
                app.end({**status, "address": terminal["identity"]})
        else:
            from task_state import Blocked

            backend = Herdr()
            if backend.state(terminal["identity"]) not in {"idle", "done"}:
                raise Blocked("stop the running legacy terminal before cancelling")
            if terminal.get("pane"):
                backend.close(terminal["identity"], terminal["pane"])


    def followup(self, terminal, job):
        if terminal["backend"] == "app":
            observation = self.inspect(terminal, check_report=False)
            if observation.get("confirmed") and observation.get("cause") == "terminal_disconnected":
                return self.launch(job)
        if terminal["backend"] == "app" and terminal.get("live_report"):
            result = self._run("send", terminal["identity"], "--file", job["packet_path"],
                               "--live-report", terminal["live_report"], "--archive-report", job["report_path"], workspace=job["cwd"])
            record = json.loads(result.stdout.splitlines()[-1]) if not result.returncode else {}
            return {**terminal, "identity": record.get("address", terminal["identity"]),
                    "delivery_status": "sent" if record.get("sent") else "uncertain",
                    "report_path": job["report_path"]}
        if terminal["backend"] == "herdr" and terminal.get("delivery_status") == "complete":
            return self.launch(job)
        return {**terminal, "delivery_status": "uncertain"}


if __name__ == "__main__":
    if sys.argv[1:2] == ["relay"]:
        sys.exit(Relay(sys.argv[2], sys.argv[3], int(sys.argv[4]), Path(sys.argv[5]), sys.argv[6]).run())
    if sys.argv[1:2] == ["program"]:
        hold_program(sys.argv[2], sys.argv[3:])
    sys.exit(main())
