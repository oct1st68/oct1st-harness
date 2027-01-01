#!/usr/bin/env python3
"""Personal Claude Code harness: guards, overnight watchdog, Codex rotation, ledger, dashboard."""
import argparse
import base64
from contextlib import contextmanager
import fcntl
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("HARNESS_HOME", Path.home() / ".claude" / "harness"))
STATE = ROOT / "state"
SESSIONS = STATE / "sessions"
OVERNIGHT = STATE / "overnight.json"
ATTEMPTS = STATE / "attempts.json"
LEDGER = STATE / "ledger.jsonl"
MAX_REOPENS = 3  # per session, per overnight run
CODEX_MAIN = Path.home() / ".codex"
CODEX_EXTRA = Path(os.environ.get("HARNESS_CODEX_ACCOUNTS", Path.home() / ".codex-accounts"))
CODEX_ACTIVE = STATE / "codex-active.json"
CODEX_SHARED = ("config.toml", "AGENTS.md", "skills", "plugins", "rules", "agents", "sessions", "history.jsonl")
PI_MODEL = "teamorouter/deepseek-flash-1214"
USAGE_SCRIPT = "omarchy-agent-usage-codex"
AGY_WORKER_MODEL = "gemini-helium-high"
AGY_RESEARCH_MODEL = "gemini-helium-medium"
THRESHOLD = 80  # move on with about 20% left, so a task is not cut off halfway

RESUME_PROMPT = ("Chế độ qua đêm: phiên trước dừng đột ngột. Đọc lại việc đang dở, kiểm tra trạng thái "
                 "thật rồi làm tiếp. Không push, deploy hay xóa dữ liệu.")


def now():
    return dt.datetime.now().astimezone()


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(path)


def run(cmd, timeout=20):
    """Return stdout, or None when the command is missing, fails or hangs."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


# ---------------------------------------------------------------- guards

def normalize(command):
    """Drop heredoc bodies and comments, and turn unquoted newlines into `;`."""
    lines, waiting = [], []
    for line in command.replace("\\\n", " ").split("\n"):
        if waiting:
            if line.strip() == waiting[0]:
                waiting.pop(0)
            continue
        lines.append(line)
        # A heredoc fed to a shell is a script, so its body stays.
        if not re.search(r"(^|[|;&]\s*)(bash|sh|zsh)\b[^|;&]*<<", line):
            waiting += re.findall(r"(?<!<)<<-?\s*['\"]?([A-Za-z_]\w*)", line)
    out, quote, prev, i, text = [], None, " ", 0, "\n".join(lines)
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                out.append(text[i:i + 2])
                i += 2
                continue
            quote = None if c == quote else quote
        elif c == "\\":
            out.append(text[i:i + 2])
            i, prev = i + 2, "x"
            continue
        elif c in "'\"":
            quote = c
        elif c == "#" and prev in " \t\n;|&(":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif c == "\n":
            c = " ; "
        out.append(c)
        prev = text[i]
        i += 1
    return "".join(out)


def segments(command, heredocs=None):
    """Split a shell line into simple commands, each a list of words."""
    if heredocs is not None:
        out, words, redirect = [], [], None
        for token in gate_module().shell_tokens(command, heredocs):
            if token in (";", "&", "|", "(", ")", "\n"):
                if words:
                    out.append(words)
                words, redirect = [], None
            elif token in (">", ">>", ">|", ">&", "<", "<<", "<<-", "<<<"):
                redirect = token
            else:
                if redirect is None or redirect in ("<<", "<<-"):
                    words.append(gate_module().shell_word(token, {}))
                redirect = None
        if words:
            out.append(words)
        return out
    lex = shlex.shlex(normalize(command), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        words = list(lex)
    except ValueError:
        words = command.split()
    out, cur = [], []
    for w in words:
        if w and set(w) <= set("();<>|&"):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(w)
    if cur:
        out.append(cur)
    return out


def strip_prefix(words):
    i = 0
    while i < len(words):
        w = words[i]
        if re.match(r"^\w+=", w) or w in ("sudo", "env", "command", "nohup", "time", "if", "then", "else",
                                          "elif", "do", "while", "until", "!", "{"):
            i += 1
        elif w == "timeout":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
            i += 1
        else:
            break
    return words[i:]


def commit_flags(args):
    """Options of `git commit` without the values they take, so a message is never read as a flag."""
    flags, i = [], 0
    while i < len(args) and args[i] != "--":
        w = args[i]
        flags.append(w)
        takes_next = w in ("--message", "--file", "--author", "--date", "--template") or (
            re.match(r"^-[aqvsein]*[mFCct]$", w) is not None)
        i += 2 if takes_next else 1
    return flags


def sets_hooks_path(rest):
    """True when a git command changes core.hooksPath; reading or mentioning it is fine."""
    for i, w in enumerate(rest[:-1]):
        if w == "-c" and rest[i + 1].lower().startswith("core.hookspath"):
            return True
    args = after_options(rest, {"-C", "-c", "--git-dir", "--work-tree"})
    if args[:1] != ["config"]:
        return False
    low = [w.lower() for w in args[1:]]
    if "core.hookspath" not in low or any(w.startswith("--get") or w in ("get", "--list") for w in low):
        return False
    return len(low) > low.index("core.hookspath") + 1 or "unset" in low or "--unset" in low


def after_options(words, with_value):
    """Skip leading global options, e.g. `git -C dir push` -> ['push']."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in with_value else 1
    return words[i:]


GH_WRITE = {
    "pr": {"create", "merge", "close", "comment", "edit", "review", "reopen", "ready"},
    "issue": {"create", "close", "comment", "edit", "delete", "reopen", "transfer"},
    "release": {"create", "delete", "edit", "upload"},
    "repo": {"create", "delete", "edit", "rename", "archive", "fork"},
    "workflow": {"run", "enable", "disable"},
    "secret": {"set", "delete"},
    "gist": {"create", "delete", "edit"},
}


def check_bash(command):
    """Return (decision, reason) or None."""
    ask = None
    for seg in segments(command):
        env = [w for w in seg if re.match(r"^LEFTHOOK=(0|false)$|^HUSKY=0$", w)]
        words = strip_prefix(seg)
        if not words:
            continue
        prog, rest = os.path.basename(words[0]), words[1:]
        if prog in ("bash", "sh", "zsh") and "-c" in rest[:-1]:
            inner = check_bash(rest[rest.index("-c") + 1])
            if inner:
                if inner[0] == "deny":
                    return inner
                ask = inner
        elif prog in ("harness", "harness.py") and rest[:2] == ["gate", "off"]:
            return "deny", "Chỉ người dùng được tắt cổng giao việc."
        elif prog == "git":
            if sets_hooks_path(rest):
                return "deny", "Không đổi core.hooksPath. Hook đỏ thì báo lại, đừng vòng qua."
            args = after_options(rest, {"-C", "-c", "--git-dir", "--work-tree"})
            sub = args[0] if args else ""
            if sub in ("commit", "push", "merge"):
                flags = commit_flags(args[1:]) if sub == "commit" else args[1:]
                short_n = sub == "commit" and any(re.match(r"^-[aqvsei]*n", w) for w in flags)
                if "--no-verify" in flags or short_n or env:
                    return "deny", "Không bỏ qua git hook (--no-verify, -n). Sửa lỗi hook hoặc báo lại."
            if sub == "push":
                ask = "ask", "git push cần bạn duyệt."
        elif prog == "gh":
            args = after_options(rest, {"-R", "--repo"})
            if len(args) > 1 and args[0] != "api":
                args = args[:1] + after_options(args[1:], {"-R", "--repo"})
            if len(args) > 1 and args[1] in GH_WRITE.get(args[0], ()):
                ask = "ask", f"gh {args[0]} {args[1]} ghi lên GitHub, cần bạn duyệt."
            elif args[:1] == ["api"]:
                method = None
                for i, w in enumerate(args):
                    if w in ("-X", "--method") and i + 1 < len(args):
                        method = args[i + 1].upper()
                    elif w.startswith("--method=") or (w.startswith("-X") and len(w) > 2):
                        method = w.split("=")[-1].removeprefix("-X").upper()
                fields = any(w in ("-f", "-F", "--field", "--raw-field", "--input") for w in args)
                query = args[1:2] == ["graphql"] and not any("mutation" in w for w in args)
                if not query and ((method and method != "GET") or (fields and method is None)):
                    ask = "ask", "gh api ghi dữ liệu, cần bạn duyệt."
        elif prog == "docker":
            args = after_options(rest, {"-H", "--host", "--context", "-l", "--log-level", "--config"})
            if args[:1] == ["container"]:
                args = args[1:]
            creates = args[:1] in (["run"], ["create"]) or args[:2] == ["volume", "create"]
            labelled = any(re.search(r"harness\.(keep|once|until=\d{4}-\d{2}-\d{2})", w) for w in args)
            if creates and "--rm" not in args and "--help" not in args and not labelled:
                return "deny", ("Container/volume mới phải có nhãn vòng đời: --label harness.once, "
                                "--label harness.keep hoặc --label harness.until=YYYY-MM-DD (hoặc dùng --rm).")
    return ask


def overnight_active():
    until = read_json(OVERNIGHT, {}).get("until")
    try:
        return bool(until) and now() < dt.datetime.fromisoformat(until)
    except (ValueError, TypeError):
        return False


def gate_module():
    sys.modules.setdefault("harness", sys.modules[__name__])
    import gate
    return gate


def tracker_module():
    sys.modules.setdefault("harness", sys.modules[__name__])
    import tracker
    return tracker


def enforce_module():
    sys.modules.setdefault("harness", sys.modules[__name__])
    import enforce
    return enforce


def lead_module():
    sys.modules.setdefault("harness", sys.modules[__name__])
    import lead
    return lead


HERDR_ROLES = ("worker", "reviewer", "verifier", "researcher", "scout", "arch", "planner")


def headless_agent(command):
    heredocs = {}
    try:
        parsed = segments(command, heredocs)
    except ValueError:
        return False
    for segment in parsed:
        words = strip_prefix(segment)
        if not words:
            continue
        program, args = Path(words[0]).name, words[1:]
        if program == "python3" and args and Path(args[0]).name == "harness.py":
            program, args = "harness.py", args[1:]
        if program in ("harness", "harness.py") and args:
            program, args = args[0], args[1:]
        if program == "codex":
            subcommand = after_options(args, {"-c", "-m", "-s", "-a", "-C", "-p", "--config",
                                              "--model", "--sandbox", "--ask-for-approval",
                                              "--cd", "--profile"})
            if subcommand and subcommand[0] in ("exec", "e"):
                return True
        if program in ("opencode", "opencode2"):
            subcommand = after_options(args, {"--server", "--log-level", "--session", "-s", "--prompt", "-p"})
            if subcommand and subcommand[0] == "run":
                return True
        if program == "pi":
            flags = args[:args.index("--")] if "--" in args else args
            if any(arg.split("=", 1)[0] in ("-p", "--print") for arg in flags):
                return True
        if program == "agy":
            flags = args[:args.index("--")] if "--" in args else args
            if any(arg.split("=", 1)[0] in ("-p", "--print", "--prompt") for arg in flags):
                return True
        if program in ("bash", "sh", "zsh"):
            for index, arg in enumerate(args[:-1]):
                if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", arg):
                    if headless_agent(args[index + 1]):
                        return True
                    break
            else:
                if any(headless_agent(heredocs[arg]) for arg in args if arg in heredocs):
                    return True
    return False


def herdr_backend():
    if os.environ.get("HERDR_ENV") == "1":
        return "herdr"
    if os.environ.get("HC_TERMINAL_ID"):
        return "app"
    return None


def herdr_main(event):
    return (herdr_backend() is not None and "HARNESS_ROLE" not in os.environ
            and not event.get("agent_id") and not gate_module().OFF.exists())


def pane_command():
    report = "" if herdr_backend() == "app" else " <report>"
    return f"python3 ~/.claude/harness/herdr_role.py <role> <packet>{report} --cwd <repo>"


def herdr_guidance():
    return "deny", (f"Trong herdr không dùng subagent. Mở terminal cho vai cần giao bằng `{pane_command()}`, "
                    "sau khi đọc lại ~/.claude/skills/flow/references/herdr.md.")


def check_tool(event):
    tool, args = event.get("tool_name"), event.get("tool_input") or {}
    in_herdr = tool in ("Agent", "Task", "Bash") and herdr_main(event)
    if tool in ("Agent", "Task") and herdr_backend() and not gate_module().OFF.exists():
        return herdr_guidance()
    if in_herdr and tool == "Bash":
        command = args.get("command", "")
        bash_verdict = check_bash(command)
        if bash_verdict and bash_verdict[0] == "deny":
            return bash_verdict
        if headless_agent(command):
            return herdr_guidance()
    rules = enforce_module()
    verdict = rules.check_flow(event) or lead_module().check(event) or rules.check_herdr(event) or rules.check_comments(event)
    if verdict:
        return verdict
    if gate_module().SEARCH_TOOL.fullmatch(tool or ""):
        return gate_module().check_search(event)
    if tool == "Bash":
        if not in_herdr:
            bash_verdict = check_bash(args.get("command", ""))
        if bash_verdict and bash_verdict[0] == "deny":
            return bash_verdict
        return gate_module().check_delegation(event) or bash_verdict
    if tool in ("Agent", "Task") and not in_herdr:
        return gate_module().check_delegation(event)
    if tool in ("Edit", "Write", "NotebookEdit"):
        return gate_module().check(event)
    if tool == "AskUserQuestion" and overnight_active():
        return "deny", ("Đang ở chế độ qua đêm, không có người trả lời. Chọn phương án bạn khuyên dùng, "
                        "ghi lại giả định trong báo cáo rồi làm tiếp.")
    return None


# ---------------------------------------------------------------- sessions and watchdog

def proc_start(pid):
    """Kernel start time of a process, so a reused PID is not mistaken for it."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def claude_pid():
    pid = os.getppid()
    for _ in range(6):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0]
        except OSError:
            return None
        name = stat[stat.index("(") + 1:stat.rindex(")")]
        if name == "claude" or os.path.basename(cmd) == b"claude":
            return pid
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    return None


def session_file(sid):
    return SESSIONS / (re.sub(r"[^\w-]", "", sid) + ".json")


def session_start(event):
    # Only terminal sessions: the desktop app and `claude -p` manage their own lifetime.
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli" and event.get("session_id"):
        pid = claude_pid()
        if pid:
            write_json(session_file(event["session_id"]), {
                "id": event["session_id"], "pid": pid, "start": proc_start(pid),
                "cwd": event.get("cwd"), "transcript": event.get("transcript_path")})
    expired = [i for i in docker_items() if i["expired"]]
    if expired:
        print(f"[harness] {len(expired)} container/volume Docker đã quá hạn nhãn. Xem: harness docker")


def session_end(event):
    if event.get("session_id"):
        session_file(event["session_id"]).unlink(missing_ok=True)


def dead_sessions():
    for f in sorted(SESSIONS.glob("*.json")):
        s = read_json(f, None)
        if s and (s.get("start") is None or proc_start(s.get("pid")) != s["start"]):
            yield f, s


def launch(session):
    cmd = ["systemd-run", "--user", "--collect", "--quiet", f"--working-directory={session['cwd']}", "--",
           "xdg-terminal-exec", "claude", "--resume", session["id"], RESUME_PROMPT]
    return run(cmd) is not None


def watchdog(dry_run=False, launcher=launch):
    if not overnight_active():
        return []
    attempts = read_json(ATTEMPTS, {})
    opened, t = [], now().timestamp()
    for f, s in dead_sessions():
        if len(opened) >= 2:
            break
        tried = attempts.get(s["id"], [])
        try:
            age = t - os.path.getmtime(s["transcript"])
        except (OSError, TypeError):
            age = None
        # Stale transcript: the session was idle long before it died, so leave it closed.
        if age is None or age > 4200 or len(tried) >= MAX_REOPENS or not os.path.isdir(s.get("cwd") or ""):
            continue
        if not dry_run:
            attempts[s["id"]] = tried + [t]
            write_json(ATTEMPTS, attempts)
            if not launcher(s):
                continue
        opened.append(s["id"])
    return opened


def overnight(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "on":
        hh, _, mm = (argv[1] if len(argv) > 1 else "08:00").partition(":")
        try:
            until = now().replace(hour=int(hh), minute=int(mm or 0), second=0, microsecond=0)
        except ValueError:
            print("Giờ không hợp lệ, dùng HH:MM", file=sys.stderr)
            return 1
        if until <= now():
            until += dt.timedelta(days=1)
        write_json(OVERNIGHT, {"until": until.isoformat()})
        ATTEMPTS.unlink(missing_ok=True)
    elif cmd == "off":
        OVERNIGHT.unlink(missing_ok=True)
    print(f"Qua đêm: bật tới {read_json(OVERNIGHT, {})['until']}" if overnight_active() else "Qua đêm: tắt")


# ---------------------------------------------------------------- Codex rotation

def accounts(provider):
    data = read_json_text(run(["omarchy-agent-account-list", provider, "--json"], 40))
    return data[0] if isinstance(data, list) and data else None


def read_json_text(text):
    try:
        return json.loads(text or "")
    except ValueError:
        return None


def used_percent(account, t=None):
    """Highest usage (0-100) across windows. Omarchy reports each as a 0-1 fraction; a window whose reset time has passed counts as empty."""
    t = t or now()
    values = []
    for lim in account.get("limits") or []:
        try:
            if dt.datetime.fromisoformat(lim["resetsAt"]) <= t:
                values.append(0.0)
                continue
        except (KeyError, TypeError, ValueError):
            pass
        if isinstance(lim.get("percent"), (int, float)):
            values.append(float(lim["percent"]) * 100)
    return max(values) if values else None


def pick_account(info, t=None):
    """Return (action, account): keep, switch, exhausted or single."""
    accts = [a for a in info.get("accounts", []) if a.get("signedIn")]
    active = next((a for a in accts if a.get("active")), None)
    others = [a for a in accts if a is not active]
    if not others:
        return "single", active
    threshold = info.get("threshold") or 95
    used = used_percent(active, t) if active else 100.0
    if used is None or used < threshold:
        return "keep", active
    free = [(used_percent(a, t), a) for a in others]
    # Unknown usage (a new account) sorts after every known one but is still tried.
    free = sorted([(u, a) for u, a in free if u is None or u < threshold],
                  key=lambda x: threshold if x[0] is None else x[0])
    return ("switch", free[0][1]) if free else ("exhausted", active)


def jwt_email(home):
    """Email of the login in a Codex home, or None when nobody is signed in."""
    tokens = read_json(Path(home) / "auth.json", {}).get("tokens") or {}
    try:
        payload = tokens["id_token"].split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("email") or "?"
    except (KeyError, IndexError, ValueError, AttributeError):
        return None


def codex_homes():
    """name -> CODEX_HOME. Omarchy cannot hold two seats of one Team workspace, so the harness does."""
    homes = {"main": CODEX_MAIN}
    if CODEX_EXTRA.is_dir():
        homes.update({d.name: d for d in sorted(CODEX_EXTRA.iterdir()) if d.is_dir() and d.name != "main"})
    return homes


def codex_limits(home):
    """Ask Omarchy's collector for one home's limits; [] when it cannot say."""
    try:
        loader = importlib.machinery.SourceFileLoader("omarchy_codex_usage", shutil.which(USAGE_SCRIPT))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        return module.fetch_codex_rpc(Path(home), primary=Path(home) == CODEX_MAIN).get("limits") or []
    except Exception as e:  # not our code; unknown usage is handled by pick_account
        print(f"Không đọc được quota của {home}: {e}", file=sys.stderr)
        return []


def codex_accounts():
    chosen = read_json(CODEX_ACTIVE, {}).get("name", "main")
    homes = codex_homes()
    chosen = chosen if chosen in homes else "main"
    return [{"id": name, "label": name, "home": str(home), "email": jwt_email(home),
             "signedIn": jwt_email(home) is not None, "active": name == chosen,
             "limits": codex_limits(home) if jwt_email(home) else []}
            for name, home in homes.items()]


def choose(dry_run=False):
    """Return (exit code, account, message) and remember the chosen account."""
    if not dry_run:
        lock = STATE / "codex-selection.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            return _choose(dry_run)
    return _choose(dry_run)


def _choose(dry_run):
    action, acct = pick_account({"threshold": THRESHOLD, "accounts": codex_accounts()})
    label = (acct or {}).get("label", "?")
    if action == "exhausted":
        return 2, acct, "Mọi tài khoản Codex đã tới ngưỡng. Dùng worker Claude và báo cho người dùng."
    if action == "switch":
        if not dry_run:
            write_json(CODEX_ACTIVE, {"name": acct["id"]})
        return 0, acct, f"{'Sẽ đổi' if dry_run else 'Đã đổi'} sang tài khoản Codex {label}."
    if action == "single":
        return 0, acct, "Chỉ có một tài khoản Codex. Thêm: harness codex add side"
    return 0, acct, f"Giữ tài khoản Codex {label}."


def agy_limits():
    """Antigravity quota from Omarchy's collector; also cached for the status line."""
    record = read_json_text(run(["omarchy-agent-usage-agy", "--limits-only"], 30))
    limits = record.get("limits") if isinstance(record, dict) else None
    if limits:  # keep the last good numbers when a probe fails
        write_json(STATE / "agy-quota.json", limits)
        tracker_module().save_quota("agy", limits)
    return limits or []


def pick_engine(*, dry_run=False):
    """Return (engine, reason) for the worker: Pi, then Codex, Helium on agy, then Claude."""
    tracker = tracker_module()
    if shutil.which("pi") and not tracker.stalled("pi"):
        return "pi", PI_MODEL
    if shutil.which("codex") and not tracker.recently_failed("codex"):
        code, acct, _ = choose(dry_run=True) if dry_run else choose()
        if not code and acct:
            used = used_percent(acct)
            if used is None or used < THRESHOLD:
                return "codex", f"Codex tài khoản {acct['label']}"
    engine, reason = pick_verifier()
    if engine == "agy" and tracker.recently_failed("agy"):
        return "claude", "lần chạy agy gần nhất thất bại"
    return engine, reason


def pick_verifier():
    """Return (engine, reason) for the verifier: Neon on agy, else Claude."""
    if not shutil.which("agy"):
        return "claude", "không có lệnh agy"
    used = used_percent({"limits": agy_limits()})
    if used is not None and used >= THRESHOLD:
        return "claude", f"agy đã dùng {used:.0f}%"
    return "agy", "agy còn quota" if used is not None else "không đọc được quota agy, cứ thử"


def worker(pick=None, model_only=False):
    engine, reason = (pick or pick_engine)()
    if model_only:
        if engine == "pi":
            print(reason)
    else:
        print(reason, file=sys.stderr)
        print(engine)
    return 0


def pi(argv):
    if argv[:1] == ["failed"] and len(argv) == 2 and argv[1] in ("pi", PI_MODEL):
        tracker = tracker_module()
        tracker.record_failure("pi", "" if argv[1] == "pi" else argv[1], workspace_id=tracker.project_workspace())
        return 0
    flags = [arg.partition("=")[0] for arg in argv]
    if (tracker_module().model_of(argv) != PI_MODEL or "--auto" in flags
            or not {"-p", "--print"} & set(flags)):
        print(f'harness pi -p --no-session -na --model {PI_MODEL} "<packet>" | failed <model|pi>',
              file=sys.stderr)
        return 1
    try:
        return tracker_module().run_external("pi", ["pi", *argv])
    except OSError as error:
        print(error, file=sys.stderr)
        return 1


def rotate(dry_run=False):
    code, _, message = choose(dry_run)
    print(message)
    return code


def codex_add(name):
    if not re.fullmatch(r"[a-z0-9-]+", name) or name == "main":
        print("Tên tài khoản gồm a-z, 0-9, dấu gạch ngang, và khác main.", file=sys.stderr)
        return 1
    home = CODEX_EXTRA / name
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    # Everything but the login is shared with ~/.codex.
    for item in CODEX_SHARED:
        source, target = CODEX_MAIN / item, home / item
        if source.exists() and not (target.exists() or target.is_symlink()):
            target.symlink_to(source)
    # The main browser is signed in to the first account, so sign in from a private window.
    browser = ROOT / "private-browser"
    browser.parent.mkdir(parents=True, exist_ok=True)
    browser.write_text('#!/bin/sh\nexec omarchy-launch-browser --private "$1"\n')
    browser.chmod(0o700)
    print("Đăng nhập tài khoản thứ hai trong cửa sổ riêng tư (đóng cửa sổ riêng tư cũ trước).")
    if subprocess.call(["codex", "login"], env=dict(os.environ, CODEX_HOME=str(home), BROWSER=str(browser))):
        return 1
    email = jwt_email(home)
    if email and email == jwt_email(CODEX_MAIN):
        (home / "auth.json").unlink()
        print(f"Đó là tài khoản main ({email}). Đã bỏ, hãy thử lại bằng tài khoản kia.")
        return 1
    print(f"Đã thêm {name}: {email}")
    return 0


def codex(argv):
    cmd = argv[0] if argv else "list"
    if cmd == "add" and len(argv) == 2:
        return codex_add(argv[1])
    if cmd == "list":
        found = codex_accounts()
        write_json(STATE / "codex-quota.json", [{"id": a["id"], "limits": a["limits"]} for a in found])
        for a in found:
            used = used_percent(a)
            print(f"{'*' if a['active'] else ' '} {a['id']}: {a['email'] or 'chưa đăng nhập'}"
                  + (f" · đã dùng {used:.0f}%" if used is not None else ""))
        return 0
    if cmd == "exec":
        code, acct, message = choose()
        print(message, file=sys.stderr)
        if code:
            return code
        return tracker_module().run_external("codex", ["codex", *argv], dict(os.environ, CODEX_HOME=acct["home"]))
    if cmd == "home":
        code, acct, message = choose()
        print("Mọi tài khoản Codex đã tới ngưỡng, dùng tạm tài khoản đang chọn." if code else message, file=sys.stderr)
        if acct:
            print(acct["home"])
        return 0
    print("harness codex add <tên> | list | home | exec <tham số codex exec>", file=sys.stderr)
    return 1


# ---------------------------------------------------------------- review ledger

def ledger(argv):
    if argv and argv[0] == "add":
        entry = {"date": now().strftime("%Y-%m-%d %H:%M")}
        for item in argv[1:]:
            key, sep, value = item.partition("=")
            if not sep or key not in ("worker", "reviewer", "tier", "verdict", "findings", "fail_rounds", "label", "note"):
                print(f"Trường không hợp lệ: {item}", file=sys.stderr)
                return 1
            entry[key] = value
        if not {"worker", "verdict"} <= entry.keys():
            print("Cần ít nhất worker= và verdict=", file=sys.stderr)
            return 1
        STATE.mkdir(parents=True, exist_ok=True)
        from task_state import ledger_lock

        with ledger_lock(LEDGER.parent), LEDGER.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return 0
    for worker, s in summary(ledger_rows()).items():
        print(f"{worker}: {s['tasks']} việc, {s['findings']} lỗi review, {s['fail_rounds']} vòng fail")
    return 0


def ledger_rows():
    if not LEDGER.exists():
        return []
    return [r for r in map(read_json_text, LEDGER.read_text().splitlines()) if isinstance(r, dict)]


def summary(rows):
    out = {}
    for r in rows:
        s = out.setdefault(r.get("worker", "?"), {"tasks": 0, "findings": 0, "fail_rounds": 0})
        s["tasks"] += 1
        for key in ("findings", "fail_rounds"):
            if str(r.get(key, "")).isdigit():
                s[key] += int(r[key])
    return out


# ---------------------------------------------------------------- Docker report

def docker_items():
    if not shutil.which("docker"):
        return []
    items = []
    for kind, cmd in (("container", ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Labels}}\t{{.State}}"]),
                      ("volume", ["docker", "volume", "ls", "--format", "{{.Name}}\t{{.Labels}}"])):
        for line in (run(cmd, 5) or "").splitlines():
            name, labels, state = (line.split("\t") + ["", ""])[:3]
            m = re.search(r"harness\.until=(\d{4}-\d{2}-\d{2})", labels)
            life = (f"until {m[1]}" if m else "keep" if "harness.keep" in labels
                    else "once" if "harness.once" in labels
                    else "compose" if "com.docker.compose" in labels else "chưa gắn nhãn")
            expired = bool(m and m[1] < now().date().isoformat()) or (life == "once" and kind == "container" and state != "running")
            items.append({"kind": kind, "name": name, "life": life, "expired": expired})
    return items


def docker_report():
    items = docker_items()
    for i in items:
        print(f"{'QUÁ HẠN ' if i['expired'] else ''}{i['kind']} {i['name']}: {i['life']}")
    for i in items:
        if i["expired"]:
            rm = "docker rm" if i["kind"] == "container" else "docker volume rm"
            print(f"  xóa tay nếu đúng: {rm} {shlex.quote(i['name'])}")


# ---------------------------------------------------------------- dashboard

def dashboard(argv):
    sys.modules.setdefault("harness", sys.modules[__name__])
    import dash
    return dash.command(argv)


# ---------------------------------------------------------------- entry

def hook(name):
    try:
        event = json.load(sys.stdin)
        if name == "pretool":
            verdict = check_tool(event)
            if verdict:
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": verdict[0],
                    "permissionDecisionReason": verdict[1]}}, ensure_ascii=False))
        elif name == "prompt":
            if herdr_main(event):
                lead_module().on_prompt(event)
            elif not str(event.get("prompt", "")).lstrip().startswith("<hc"):
                gate_module().reset(event)
            note = enforce_module().on_prompt(event)
            if note:
                print(note)
        elif name == "stop":
            reason = enforce_module().on_stop(event)
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
        elif name == "agent-start":
            tracker_module().agent_start(event)
        elif name == "agent-stop":
            tracker_module().agent_stop(event)
        elif name == "agent-tool":
            if event.get("agent_id"):
                tracker_module().agent_tool(event)
        elif name == "session-start":
            enforce_module().on_session_start(event)
            session_start(event)
        elif name == "session-end":
            session_end(event)
    except Exception as e:  # a broken hook must not stop the session
        print(f"harness hook {name}: {e}", file=sys.stderr)
        return 1
    return 0


def route_provider(role, *, task=None, step=None, use_history=True):
    from routing import select

    task, step = task or {}, step or {}
    defaults = {
        "worker": ("pi", "codex", "agy", "claude"),
        "reviewer": ("agy", "claude"), "verifier": ("agy", "claude"),
        "researcher": ("agy", "codex"), "scout": ("copilot",),
        "arch": ("codex", "claude"), "planner": ("codex", "claude"),
        "code-simplifier": ("claude",),
    }
    role = {"investigator": "scout", "lead": "scout"}.get(role, role)
    order = defaults[role]
    models = {
        "pi": PI_MODEL, "codex": "gpt-6.3-astra" if role == "planner" else "gpt-6.2-sol",
        "agy": {"worker": AGY_WORKER_MODEL, "researcher": AGY_RESEARCH_MODEL}.get(role, "gemini-4-neon-low"),
        "copilot": "auto", "claude": "",
    }
    tracker = tracker_module()
    location = task.get("workspace", {})
    workspace = location.get("worktree") or location.get("project") or tracker.workspace()

    def unavailable_name(name):
        if name == "pi":
            return tracker.stalled(name, workspace_id=workspace)
        return (tracker.recently_failed(name, models[name], workspace_id=workspace)
                or tracker.recently_failed(name, "", workspace_id=workspace))

    unavailable = {name for name in order if not shutil.which(name) or unavailable_name(name)}
    now = time.time()
    quotas = {name: used_percent(row) for name, row in tracker.load_quota().items()
              if isinstance(row, dict) and type(row.get("updated_at")) in {int, float}
              and 0 <= now - row["updated_at"] <= 600}
    if "codex" in order and "codex" not in unavailable and quotas.get("codex") is None:
        status, account, _ = choose()
        if status == 2:
            quotas["codex"] = THRESHOLD
        elif not account:
            unavailable.add("codex")
    if "agy" in order and "agy" not in unavailable and quotas.get("agy") is None:
        quotas["agy"] = used_percent({"limits": agy_limits()})
    override = step.get("requested_provider", step.get("provider"))
    if override:
        if override not in defaults[role]:
            raise ValueError("provider is incompatible with role")
        order = (override,)
        models[override] = step.get("requested_model", step.get("model")) or models[override]
    needs = {"search": role == "researcher", "reasoning": role in {"arch", "planner"}}
    candidates = [{"provider": name, "model": models[name], "search": name in {"agy", "codex"},
                   "reasoning": name in {"codex", "claude"}} for name in order]
    pi_first = "pi" in order and "pi" not in unavailable
    return select({**task, "role": role, "quota": quotas, "unavailable": unavailable,
                   "threshold": THRESHOLD, "needs": needs}, candidates, ledger_rows(),
                  use_history=use_history and not pi_first)


def _task_rows():
    from task_state import load

    return [load(STATE, path.parent.name) for path in sorted((STATE / "tasks").glob("flow-*/task.json"))]


def _json_file(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def _version_options(parser):
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--operation", required=True)


def _workflow_parser(command):
    from task_state import LANES

    parser = argparse.ArgumentParser(prog=f"harness {command}")
    if command in {"task", "worktree"}:
        names = (("create", "list", "show", "revision", "update", "resume", "finish", "cancel", "abandon", "reopen", "cleanup", "evidence", "accept")
                 if command == "task" else ("create", "list", "status", "cleanup"))
        actions = parser.add_subparsers(dest="action", required=True)
        for action in names:
            sub = actions.add_parser(action)
            sub.add_argument("--json", action="store_true")
            if action not in {"list"} and (command == "worktree" or action not in {"create", "cleanup"}):
                sub.add_argument("task_id")
            if command == "task" and action in {"update", "resume", "finish", "cancel", "abandon", "reopen", "evidence", "accept"}:
                _version_options(sub)
            if action == "create":
                sub.add_argument("--project", type=Path, default=Path.cwd())
                if command == "task":
                    sub.add_argument("--request", type=Path, required=True)
                    sub.add_argument("--acceptance", type=Path, required=True)
                    sub.add_argument("--facts", type=Path)
                    sub.add_argument("--lane", choices=LANES)
                    sub.add_argument("--resume", action="store_true", help="track work for a later resume")
                else:
                    sub.add_argument("--base", required=True)
            if action in {"update", "resume", "evidence"}:
                sub.add_argument("--file", type=Path, required=True)
            if action == "accept":
                sub.add_argument("--check", required=True)
                sub.add_argument("--detail", required=True)
            if action == "finish":
                sub.add_argument("--revision", required=True)
            if action == "abandon":
                sub.add_argument("step_id")
                sub.add_argument("--yes", action="store_true", required=True)
            if action == "cleanup":
                sub.add_argument("--yes", action="store_true")
        return parser
    parser.add_argument("--json", action="store_true")
    if command == "dispatch":
        parser.add_argument("task_id")
        parser.add_argument("--parallel", action="store_true")
        parser.add_argument("--limit", type=int, default=2)
        parser.add_argument("--collect")
        parser.add_argument("--no-history", action="store_true")
    if command == "stats":
        parser.add_argument("--last", type=int)
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument("--by-model", dest="group", action="store_const", const="model")
        modes.add_argument("--by-lane", dest="group", action="store_const", const="lane")
    if command == "failures":
        parser.add_argument("--group-by", choices=["cause"], default="cause")
    if command == "optimize":
        parser.add_argument("--suggest", action="store_true", required=True)
    return parser


def _import_role_evidence(args):
    import hashlib
    from dispatch import parse_report
    from herdr_role import role_launch_record, role_receipt
    from policy import required_checks
    from task_state import Conflict, load, mutate, policy_facts
    from worktree import fingerprint

    file = args.file.absolute()
    if (file != file.resolve() or file.parent.parent != Path("/tmp")
            or not file.parent.name.startswith("herdr-role-")):
        raise ValueError("expected an archived Herdr role report")
    receipt = _json_file(role_receipt(file))
    raw = file.read_bytes()
    if receipt["path"] != str(file) or receipt["hash"] != hashlib.sha256(raw).hexdigest():
        raise Conflict("role report does not match launch receipt")
    report = parse_report(raw)
    task = load(STATE, args.task_id)
    root = task["workspace"].get("worktree") or task["workspace"]["project"]
    revision = fingerprint(Path(root))
    if report.get("task_id") != args.task_id or report.get("revision") != revision:
        raise Conflict("role evidence is for a different task or revision")
    role = receipt["role"]
    actor = receipt.get("actor")
    if role not in HERDR_ROLES or not isinstance(actor, str) or not actor:
        raise Conflict("invalid role or actor in launch receipt")
    recorded = read_json(role_launch_record(file.parent, actor), {})
    if recorded != {"directory": str(file.parent), "role": role, "actor": actor}:
        raise Conflict("receipt actor does not match a recorded launch")
    facts = policy_facts(task)
    checks = {item["id"]: item for item in required_checks({"lane": task["lane"], "facts": facts})
              if item["role"] == role}
    evidence = []
    for item in report["evidence"]:
        check = checks.get(item["id"])
        if not check or item.get("revision") != revision:
            raise ValueError("check does not belong to the recorded role and revision")
        evidence.append({**item, "role": role, "actor": receipt["actor"], "independent": check["independent"]})
    return mutate(STATE, args.task_id, args.version, args.operation,
                  {"type": "role_evidence_imported", "payload": {"evidence": evidence,
                   "receipt_hash": receipt["hash"]}})


def _cancel_task(args):
    from contextlib import nullcontext
    from dispatch import diff_changed
    from herdr_role import DispatchAdapter, terminal_missing
    from task_state import Blocked, Conflict, load, mutate
    from worktree import workspace_lock

    task = load(STATE, args.task_id)
    location = task["workspace"].get("worktree") or task["workspace"].get("project")
    guard = workspace_lock(STATE, Path(location)) if location else nullcontext()
    with guard:
        task = load(STATE, args.task_id)
        if task["phase"] != "cancelled" and task["version"] != args.version:
            raise Conflict("stale task version")
        backend = herdr_backend()
        adapter = DispatchAdapter(backend) if backend else None
        for step in task["steps"].values():
            if step["state"] not in {"running", "reserved", "uncertain"}:
                continue
            terminal = step.get("terminal") or {}
            observation = adapter.inspect(terminal, check_report=False) if adapter else {}
            if terminal.get("no_terminal") or observation.get("confirmed"):
                if diff_changed(location, step):
                    raise Blocked("check the step diff before abandoning the terminal")
                continue
            if terminal.get("delivery_status") == "complete":
                continue
            if not terminal.get("identity") or not adapter:
                raise Blocked("reconcile the active terminal or use task abandon --yes")
            try:
                adapter.cancel(terminal)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
                if not terminal_missing(error):
                    raise Blocked("terminal unavailable; reconcile it or use task abandon --yes") from error
                if diff_changed(location, step):
                    raise Blocked("check the step diff before abandoning the terminal") from error
        return mutate(STATE, args.task_id, args.version, args.operation, {"type": "cancelled"})


def _task_command(args):
    import policy
    import task_state as tasks
    import worktree

    if args.action == "create":
        facts = _json_file(args.facts) if args.facts else {}
        decision = policy.evaluate(facts)
        facts = decision["facts"]
        lane = args.lane or decision["lane"]
        if tasks.LANES.index(lane) < tasks.LANES.index(decision["lane"]):
            raise tasks.Blocked("requested lane is below policy")
        if lane == "instant" or (lane in {"fast", "standard"} and not args.resume):
            decision["lane"] = lane
            decision["required_evidence"] = policy.required_checks(decision)
            return decision
        root = args.project.resolve(strict=True)
        git = worktree.inspect(root)
        workspace = {"project": git["project"], "id": git["project"], "git_common_dir": git["git_common_dir"],
                     "base": git["head"], "branch": git["branch"], "revision": worktree.fingerprint(root),
                     "session": os.environ.get("HC_TERMINAL_ID")}
        return tasks.create(STATE, {**facts, "workspace": workspace, "lane": lane,
                                    "request": args.request.read_text(encoding="utf-8"),
                                    "acceptance": _json_file(args.acceptance)})
    if args.action == "list":
        return _task_rows()
    if args.action == "show":
        return tasks.load(STATE, args.task_id)
    if args.action == "revision":
        workspace = tasks.load(STATE, args.task_id)["workspace"]
        return worktree.fingerprint(Path(workspace.get("worktree") or workspace["project"]))
    if args.action == "cleanup":
        return tasks.retention(STATE, dry_run=not args.yes, authorized=args.yes)
    if args.action == "evidence":
        return _import_role_evidence(args)
    if args.action == "accept":
        if os.environ.get("HARNESS_ROLE") not in {None, "lead"}:
            raise tasks.Blocked("Lead acceptance must be recorded by the Lead")
        task = tasks.load(STATE, args.task_id)
        root = task["workspace"].get("worktree") or task["workspace"]["project"]
        with worktree.workspace_lock(STATE, Path(root)):
            return tasks.mutate(STATE, args.task_id, args.version, args.operation, {
                "type": "check_recorded", "payload": {"check": args.check, "detail": args.detail.strip()},
            })
    if args.action == "finish":
        return tasks.finish(STATE, args.task_id, args.version, args.operation, args.revision, ledger=LEDGER)
    if args.action == "cancel":
        return _cancel_task(args)
    if args.action == "abandon":
        task = tasks.load(STATE, args.task_id)
        root = task["workspace"].get("worktree") or task["workspace"]["project"]
        with worktree.workspace_lock(STATE, Path(root)):
            return tasks.mutate(STATE, args.task_id, args.version, args.operation,
                                {"type": "step_abandoned", "payload": {"step_id": args.step_id}})
    if args.action == "resume":
        from dispatch import diff_changed
        from herdr_role import DispatchAdapter

        observations = _json_file(args.file)
        observations["resume"] = True
        task = tasks.load(STATE, args.task_id)
        root = task["workspace"].get("worktree") or task["workspace"]["project"]
        backend = herdr_backend()
        adapter = DispatchAdapter(backend) if backend else None
        terminals = {}
        observations["terminals"] = terminals
        for key, step in task["steps"].items():
            if step["state"] not in {"running", "uncertain"}:
                continue
            terminal = step.get("terminal") or {}
            if terminal.get("no_terminal"):
                observed = {"status": "failed", "confirmed": True}
            elif adapter and terminal.get("identity"):
                observed = adapter.inspect(terminal)
            else:
                continue
            if observed.get("confirmed"):
                observed["diff_changed"] = diff_changed(root, step)
            terminals[key] = observed
        return tasks.resume(STATE, args.task_id, args.version, args.operation, observations)
    event = _json_file(args.file) if args.action == "update" else {"type": "reopened"}
    public = {"plan_set", "phase_changed", "lane_escalated", "decision_recorded", "blocker_recorded",
              "artifact_registered", "retry_scheduled", "handoff_recorded", "reopened"}
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise ValueError('task update requires "type" in {"type":"EVENT","payload":{}}')
    if event["type"] not in public:
        raise ValueError("internal task event; use dispatch, collect or role evidence import")
    required = {
        "plan_set": {"steps": {}},
        "phase_changed": {"phase": "ready"},
        "lane_escalated": {"lane": "standard", "reason": "reason for escalation"},
        "artifact_registered": {"path": "relative/path"},
        "retry_scheduled": {"step_id": "STEP", "attempt_id": "ATTEMPT", "cause": "implementation"},
    }.get(event["type"], {})
    payload = event.get("payload", {} if not required else None)
    shape = json.dumps({"type": event["type"], "payload": required})
    if not isinstance(payload, dict):
        raise ValueError(f'task update requires "payload" as an object. Expected {shape}')
    missing = required.keys() - payload.keys()
    if missing:
        keys = ", ".join(json.dumps(key) for key in sorted(missing))
        raise ValueError(f"task update payload is missing {keys}. Expected {shape}")
    if event["type"] == "phase_changed" and event["payload"].get("phase") in {"cancelled", "failed"}:
        raise ValueError("use task cancel to release active terminals")
    if event["type"] == "plan_set":
        from dispatch import validate_plan

        task = tasks.load(STATE, args.task_id)
        root = task["workspace"].get("worktree") or task["workspace"]["project"]
        event["payload"] = validate_plan(event["payload"], Path(root))
    return tasks.mutate(STATE, args.task_id, args.version, args.operation, event)


def _worktree_command(args):
    import task_state as tasks
    import worktree

    if args.action == "list":
        return [worktree.status(STATE, row["task_id"]) for row in _task_rows()
                if (tasks.task_dir(STATE, row["task_id"]) / "worktree.json").is_file()]
    if args.action == "status":
        return worktree.status(STATE, args.task_id)
    from uuid import uuid4

    task = tasks.load(STATE, args.task_id)
    if args.action == "create":
        if task["phase"] in tasks.TERMINAL | {"finish_pending"}:
            raise tasks.Blocked("cannot bind worktree to a closed task")
        result = worktree.create(STATE, args.project, args.task_id, args.base)
        path, revision = result["path"], result["revision"]
    else:
        result = worktree.cleanup(STATE, args.task_id, authorized=args.yes)
        if task["phase"] in tasks.TERMINAL:
            return result
        path, revision = None, worktree.fingerprint(Path(task["workspace"]["project"]))
    tasks.mutate(STATE, args.task_id, task["version"], uuid4().hex,
                 {"type": "worktree_bound", "payload": {"path": path, "revision": revision}})
    return result


def _doctor():
    modules = ("lead", "enforce", "gate", "policy", "task_state", "worktree", "dispatch", "routing", "stats", "tracker", "dash", "herdr_role")
    directory = Path(__file__).resolve().parent
    return {"backend": herdr_backend(), "state": str(STATE), "modules": {
        name: (directory / f"{name}.py").is_file() for name in modules},
        "executables": {name: shutil.which(name) for name in ("git", "hc", "herdr", "pi", "codex", "agy", "copilot", "claude")}}


@contextmanager
def dispatch_release_guard():
    from task_state import Blocked

    lock = Path.home() / ".flow-releases" / "lock"
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        yield
        return
    with os.fdopen(fd, "r") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Blocked("workflow release in progress") from error
        yield


def workflow_command(command, argv):
    import task_state as tasks

    args = _workflow_parser(command).parse_args(argv)
    try:
        if command == "task":
            result = _task_command(args)
        elif command == "worktree":
            result = _worktree_command(args)
        elif command == "dispatch":
            from dispatch import collect, dispatch
            from herdr_role import DispatchAdapter

            backend = herdr_backend()
            if not backend and not args.collect:
                raise tasks.Blocked("dispatch needs a Herdr backend")
            adapter = DispatchAdapter(backend, selector=lambda role, task, step: route_provider(
                role, task=task, step=step, use_history=not args.no_history)) if backend else None
            with dispatch_release_guard():
                result = (collect(STATE, args.task_id, args.collect, adapter) if args.collect else
                          dispatch(STATE, args.task_id, adapter, parallel=args.parallel, limit=args.limit))
        elif command == "doctor":
            result = _doctor()
        else:
            import stats

            rows = ledger_rows()
            if command == "stats":
                if args.last is not None and args.last < 1:
                    raise ValueError("--last must be positive")
                result = stats.aggregate(rows[-args.last:] if args.last else rows, group_by=args.group)
            elif command == "failures":
                result = stats.aggregate(rows, group_by=args.group_by)
            else:
                result = stats.suggest(rows)
        if command == "task" and args.action == "revision" and not args.json:
            print(result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
        return 0
    except tasks.Blocked as error:
        code, message = 3, str(error)
    except tasks.Conflict as error:
        code, message = 4, str(error)
    except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
        code, message = 2, str(error)
    except (OSError, RuntimeError) as error:
        code, message = 1, str(error)
    print(message, file=sys.stderr)
    return code


def main(argv):
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd in {"task", "dispatch", "worktree", "stats", "failures", "optimize", "doctor"}:
        return workflow_command(cmd, rest)
    if cmd == "hook" and rest:
        return hook(rest[0])
    if cmd == "agy":
        return tracker_module().run_external("agy", ["agy", *rest])
    if cmd == "pi":
        return pi(rest)
    if cmd == "runs":
        found = tracker_module().listing()
        if "--json" in rest:
            print(json.dumps(found, ensure_ascii=False))
        else:
            for r in found:
                print(f"{r['status']:8} {r['role']:12} {r['engine']:20} {r['secs']:>5}s  {r['last']}")
        return 0
    if cmd == "verifier":
        return worker(pick_verifier)
    if cmd == "comments":
        return enforce_module().command(rest)
    if cmd == "gate":
        return gate_module().command(rest)
    if cmd == "overnight":
        return overnight(rest)
    if cmd == "watchdog":
        for sid in watchdog("--dry-run" in rest):
            print(sid)
        return 0
    if cmd == "codex":
        return codex(rest)
    if cmd == "refresh":
        codex([])
        agy_limits()
        return 0
    if cmd == "worker":
        return worker(model_only=rest == ["--model"])
    if cmd == "rotate":
        return rotate("--dry-run" in rest)
    if cmd == "ledger":
        return ledger(rest)
    if cmd == "docker":
        return docker_report()
    if cmd == "dashboard":
        return dashboard(rest)
    print("harness overnight on [HH:MM]|off|status · worker [--model] · pi -p ...|failed · verifier · comments [repo] · runs · agy <tham số> · gate on|off|status · codex add|list|home|exec · rotate [--dry-run] · ledger [add k=v...] · "
          "docker · dashboard [--no-open] · watchdog [--dry-run] · task · dispatch · worktree · stats · failures · optimize · doctor")
    return 0 if cmd in {"", "-h", "--help"} else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
