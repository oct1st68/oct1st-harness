"""One file per agent run (Claude subagent, Codex or agy) so the side pane can show them."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import harness as h

RUNS = h.STATE / "runs"
KEEP = 6 * 3600  # seconds a finished or stale run stays listed
MODEL_ENGINES = ("opencode", "pi")
FAILURE_WINDOW = 1800
FAILURE_LIMIT = 3


def path(rid):
    return RUNS / (Path(str(rid)).name + ".json")


def save(run):
    h.write_json(path(run["id"]), run)


def clip(text, width=70):
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())[:width]


def workspace():
    return clip(os.environ.get("HARNESS_WORKSPACE") or "", 64)


def project_workspace():
    explicit = workspace()
    if explicit:
        return explicit
    cwd = Path.cwd().resolve()
    root = next((path for path in (cwd, *cwd.parents)
                 if path not in {Path("/"), Path("/tmp"), Path.home()} and (path / ".git").exists()), None)
    return clip(str(root), 64) if root else ""


def quota_path(path=None):
    return Path(path) if path else h.STATE / "quota.json"


def load_quota(provider=None, path=None, default=None):
    target = quota_path(path)
    try:
        data = json.loads(target.read_text() or "{}")
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return data.get(str(provider), default) if provider else data


def save_quota(provider, limits, path=None):
    target = quota_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.with_suffix(target.suffix + ".lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        try:
            data = json.loads(target.read_text() or "{}")
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        data[str(provider)] = {"limits": limits, "updated_at": time.time()}
        handle, temp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
        try:
            with os.fdopen(handle, "w") as stream:
                json.dump(data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, target)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
        folder = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    return data


# ---- Claude subagents, reported by hooks

def agent_start(event):
    if event.get("agent_id"):
        save({"id": event["agent_id"], "role": clip(event.get("agent_type") or "agent", 20), "engine": "claude",
              "start": time.time(), "end": None, "ok": None, "last": ""})


def agent_stop(event):
    run = h.read_json(path(event.get("agent_id") or "-"), None)
    if run:
        run.update(end=time.time(), ok=True)
        save(run)


def agent_tool(event):
    run = h.read_json(path(event.get("agent_id") or "-"), None)
    if not run or event.get("tool_name") == "SubagentHandback":  # the report itself, not work
        return
    args = event.get("tool_input") or {}
    hint = args.get("file_path") or args.get("command") or args.get("pattern") or args.get("url") or ""
    run["last"] = clip(f"{event.get('tool_name')} {hint}")
    save(run)


# ---- Codex and agy, run through the harness

def model_of(argv):
    for i, word in enumerate(argv):
        if word == "--":
            break
        flag, equals, value = word.partition("=")
        if equals and flag in ("-m", "--model"):
            return value
        if word in ("-m", "--model") and i + 1 < len(argv):
            return argv[i + 1]
    return ""


def report_comments(command):
    repo = next((command[i + 1] for i, w in enumerate(command[:-1]) if w in ("-C", "--cd")), os.getcwd())
    found = h.enforce_module().scan(repo)
    if found:
        print("harness: worker thêm comment, trả lại cho nó xóa:\n  " + "\n  ".join(found[:20]), file=sys.stderr)


def run_external(engine, command, env=None):
    """Run the command, keeping a record of it. Its stderr is passed on, and the last line is remembered."""
    pid = os.getpid()
    run = {"id": f"{engine}-{pid}-{int(time.time())}", "role": clip(os.environ.get("HARNESS_ROLE") or ("worker" if engine in ("codex", *MODEL_ENGINES) else engine), 20),
           "engine": clip(model_of(command) or engine, 24), "start": time.time(), "end": None, "ok": None,
           "last": "", "pid": pid, "pid_start": h.proc_start(pid), "workspace": project_workspace()}
    if engine in MODEL_ENGINES:
        run["model"] = model_of(command)
        run["engine"] = run["model"] or engine
    save(run)
    code = 1
    try:
        try:
            child = subprocess.Popen(command, env=env, stderr=subprocess.PIPE)
        except OSError:
            if engine in MODEL_ENGINES:
                run.update(model="", engine=engine)
            raise

        def relay():
            saved = 0.0
            for raw in child.stderr:
                sys.stderr.buffer.write(raw)
                sys.stderr.flush()
                line = clip(raw.decode(errors="replace"))
                if line:
                    run["last"] = line
                    if time.time() - saved > 1:
                        saved = time.time()
                        save(run)

        thread = threading.Thread(target=relay, daemon=True)
        thread.start()
        code = child.wait()
        thread.join(2)
        if not thread.is_alive():
            child.stderr.close()
        if run["role"] == "worker" and (engine in MODEL_ENGINES or os.environ.get("HARNESS_ROLE") == "worker"):
            report_comments(command)
    finally:
        run.update(end=time.time(), ok=code == 0)
        save(run)
    return code


# ---- reading

def record_failure(engine, model, workspace_id=None):
    now = time.time()
    save({"id": f"{engine}-{uuid.uuid4().hex}", "role": "worker", "engine": model or engine,
          "model": model, "start": now, "end": now, "ok": False, "last": "",
          "workspace": workspace() if workspace_id is None else clip(workspace_id, 64)})


def recent_runs(engine, model=None, workspace_id=None):
    now = time.time()
    scope = workspace() if workspace_id is None else clip(workspace_id, 64)
    runs = []
    for file in RUNS.glob(f"{engine}-*.json"):
        run = h.read_json(file, {})
        if model is not None and run.get("model", "") != model:
            continue
        if scope and run.get("workspace", "") != scope:
            continue
        end = run.get("end")
        if end is not None and now - FAILURE_WINDOW <= end <= now:
            runs.append(run)
    runs.sort(key=lambda run: run["end"])
    return runs


def recently_failed(engine, model=None, workspace_id=None):
    runs = recent_runs(engine, model, workspace_id)
    return bool(runs) and runs[-1].get("ok") is False


def failure_streak(engine, model=None, workspace_id=None):
    streak = 0
    for run in reversed(recent_runs(engine, model, workspace_id)):
        if run.get("ok") is not False:
            break
        streak += 1
    return streak


def stalled(engine, model=None, workspace_id=None):
    return failure_streak(engine, model, workspace_id) >= FAILURE_LIMIT


def listing(t=None):
    t = t or time.time()
    out = []
    for file in RUNS.glob("*.json"):
        run = h.read_json(file, None)
        if not run:
            continue
        end = run.get("end")
        if t - (end or run["start"]) > KEEP:
            file.unlink(missing_ok=True)
            continue
        if end:
            status = "done" if run.get("ok") else "failed"
        elif run.get("pid") and h.proc_start(run["pid"]) != run.get("pid_start"):
            status = "lost"
        else:
            status = "running"
        secs = int((end or t) - run["start"]) if status != "lost" else 0
        out.append({"id": run["id"], "role": run["role"], "engine": run["engine"], "status": status,
                    "secs": max(0, secs), "last": run.get("last", ""), "start": run["start"]})
    out.sort(key=lambda r: (r["status"] != "running", -r["start"]))
    return out[:30]
