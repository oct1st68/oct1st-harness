from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shlex
from uuid import uuid4

from task_state import Blocked, Conflict, artifact_path, atomic_write, classify_failure, load, mutate, policy_facts, task_dir
from worktree import fingerprint, workspace_lock


ACTIVE = {"reserved", "running", "uncertain"}
CHECK_ROLES = {"reviewer", "verifier"}


def _inside(root, raw):
    value = Path(raw)
    if ".." in value.parts or not (root / value).is_relative_to(root):
        raise ValueError("path escapes worktree")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or path == root or ".git" in path.relative_to(root).parts:
        raise ValueError("invalid ownership path")
    return str(path)


def validate_plan(plan, worktree):
    root = Path(worktree).resolve()
    raw = plan["steps"]
    if isinstance(raw, list):
        steps = {}
        for step in raw:
            key = step["id"]
            if key in steps:
                raise ValueError("duplicate step ID")
            steps[key] = step
    elif isinstance(raw, dict):
        steps = raw
    else:
        raise ValueError("invalid plan steps")
    validated = {}
    for key, step in steps.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", key):
            raise ValueError("invalid step ID")
        paths = step.get("owned_paths") or []
        dependencies = step.get("dependencies") or []
        if not isinstance(paths, list) or not isinstance(dependencies, list):
            raise ValueError("invalid ownership or dependencies")
        if step.get("role") == "worker" and not paths:
            raise ValueError("worker must declare owned paths")
        if any(dep not in steps for dep in dependencies):
            raise ValueError("unknown dependency")
        validated[key] = {**step, "owned_paths": sorted({_inside(root, path) for path in paths}),
                          "dependencies": dependencies}

    visiting, visited = set(), set()

    def visit(key):
        if key in visiting:
            raise ValueError("cyclic dependency")
        if key not in visited:
            visiting.add(key)
            for dependency in validated[key]["dependencies"]:
                visit(dependency)
            visiting.remove(key)
            visited.add(key)

    for key in validated:
        visit(key)
    return {**plan, "steps": validated}


def _root(task):
    project = task["workspace"].get("worktree") or task["workspace"].get("project")
    if not project:
        raise ValueError("task needs a worktree or project")
    return Path(project).resolve()


def _active(state, root):
    for record in (Path(state) / "tasks").glob("flow-*/task.json"):
        task = load(state, record.parent.name)
        if not (task["workspace"].get("worktree") or task["workspace"].get("project")) or _root(task) != root:
            continue
        if task["phase"] in {"cancelled", "failed", "completed"}:
            continue
        for step in task["steps"].values():
            if step["state"] in ACTIVE:
                yield step


def _conflicts(candidate, active, root):
    role = candidate["role"]
    for step in active:
        active_role = step["role"]
        if role in CHECK_ROLES and active_role == "worker" or role == "worker" and active_role in CHECK_ROLES:
            return True
        for left in candidate["owned_paths"]:
            for right in step.get("owned_paths") or []:
                own, other = Path(left), Path(_inside(root, right))
                if own.is_relative_to(other) or other.is_relative_to(own):
                    return True
    return False


def _mutate(state_dir, task_id, kind, **payload):
    for _ in range(5):
        task = load(state_dir, task_id)
        try:
            return mutate(state_dir, task_id, task["version"], uuid4().hex, {"type": kind, "payload": payload})
        except Conflict:
            if load(state_dir, task_id)["version"] == task["version"]:
                raise
    raise Conflict("task changed during dispatch")


def _job(directory, root, task, step_id, step, attempt, revision):
    relative = Path("workers" if step["role"] == "worker" else "checks", step_id, attempt)
    packet_path, report_path = directory / relative / "packet.md", directory / relative / "report.md"
    packet_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    job = {
        "task_id": task["task_id"], "step_id": step_id, "attempt_id": attempt, "revision": revision,
        "scope": step.get("scope"), "role": step["role"], "cwd": str(root), "owned_paths": step["owned_paths"],
        "provider": step.get("provider"), "model": step.get("model"), "packet_path": str(packet_path),
        "allowed_interfaces": step.get("allowed_interfaces"), "requirement_ids": step.get("requirement_ids"),
        "checks": step.get("checks"), "acceptance": task["acceptance"],
        "report_path": str(report_path), "name": f"flow-{attempt[:23]}",
    }
    from policy import required_checks

    facts = policy_facts(task)
    checks = [item for item in required_checks({"lane": task["lane"], "facts": facts})
              if item["role"] == step["role"]]
    schema = {key: job[key] for key in ("task_id", "step_id", "attempt_id", "revision", "scope")}
    schema["evidence"] = [{"id": item["id"], "passed": False, "revision": revision,
                           "independent": item["independent"], "detail": "Describe the evidence."} for item in checks]
    if step["role"] == "worker":
        schema["output_revision"] = revision
    request = artifact_path(directory, task["request"]).read_text(encoding="utf-8")
    context = job
    if job["provider"] in {"codex", "claude"}:
        fields = ("role", "cwd", "owned_paths", "allowed_interfaces", "requirement_ids", "checks", "acceptance")
        context = {key: job[key] for key in fields if job[key] is not None}
        guidance = (
            "Return evidence for the listed checks. Keep report identifiers, scope and independence flags. "
            "Base each passing result on a command, result or citation. "
            "Set your own command timeouts and manage your own context."
        )
    else:
        guidance = (
            "1. Confirm the task, scope and acceptance checks below.\n"
            "2. Do the assigned work. Run the listed checks and capture their results.\n"
            "3. Copy the report fields exactly. Mark a check passed only when observed and "
            "replace its detail with the command, result or citation."
        )
    if step["role"] == "worker":
        command = shlex.join([
            "python3", "-c",
            'import sys; from pathlib import Path; '
            'sys.path.insert(0, str(Path.home() / ".claude/harness")); '
            'from worktree import fingerprint; print(fingerprint(Path(sys.argv[1]), sys.argv[2:]))',
            str(root), *step["owned_paths"],
        ])
        guidance += (
            "\nNO COMMENTS. Add no comments or docstrings. Leave existing ones intact. "
            "Tool-required directives are allowed. "
            "After edits, run this command and use its result for output_revision and post-edit evidence.\n"
            f"{command}"
        )
    atomic_write(packet_path, f"Goal\n{request}\n\nFacts, constraints and acceptance\n"
                 f"{json.dumps(context, ensure_ascii=False, indent=2)}\n\n{guidance}\n"
                 "Include exactly one marker block, even if your role has its own report format.\n"
                 f"\nREPORT_JSON_BEGIN\n{json.dumps(schema, ensure_ascii=False, indent=2)}\nREPORT_JSON_END\n")
    return job


def _launch(state, root, adapter, job, terminal=None):
    try:
        result = adapter.followup(terminal, job) if terminal else adapter.launch(job)
        if not isinstance(result, dict):
            raise ValueError("launch returned no terminal record")
        confirmed = result.get("identity") and result.get("delivery_status") not in {"unknown", "uncertain"}
        status = "running" if confirmed else "uncertain"
    except (OSError, RuntimeError, ValueError) as error:
        status = "uncertain"
        result = {**(terminal or {}), "delivery_status": "uncertain", "error": str(error)}
    with workspace_lock(state, root):
        _mutate(state, job["task_id"], "step_launched", step_id=job["step_id"],
                attempt_id=job["attempt_id"], terminal={**result, "provider": job.get("provider")}, state=status)


def dispatch(state, task_id, adapter, *, parallel=False, limit=2):
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("dispatch limit must be between 1 and 32")
    root = _root(load(state, task_id))
    directory = task_dir(state, task_id)
    jobs = []
    snapshot = load(state, task_id)
    preliminary = validate_plan(snapshot, root)
    selector = getattr(adapter, "select", None)
    decisions = {
        key: selector(snapshot, step) for key, step in preliminary["steps"].items()
        if selector and step["state"] == "pending"
        and all(preliminary["steps"][dep]["state"] == "completed" for dep in step["dependencies"])
    }
    with workspace_lock(state, root):
        task = load(state, task_id)
        if task["version"] != snapshot["version"]:
            raise Conflict("task changed while selecting providers")
        plan = validate_plan(task, root)
        if task["phase"] not in {"ready", "investigating", "planning", "implementing", "checking", "fixing"}:
            raise Blocked("task is not ready for dispatch")
        active = list(_active(state, root))
        for step_id, step in plan["steps"].items():
            if len(active) >= limit or (not parallel and jobs):
                break
            if step["state"] != "pending" or _conflicts(step, active, root):
                continue
            if any(plan["steps"][key]["state"] != "completed" for key in step["dependencies"]):
                continue
            selection = decisions.get(step_id)
            if selection:
                if not selection["provider"]:
                    if jobs:
                        continue
                    raise Blocked(selection["reason"])
                step = {**step, "provider": selection["provider"], "model": selection["model"]}
            revision = fingerprint(root, step["owned_paths"] if step["role"] == "worker" else ())
            if step["role"] in CHECK_ROLES and any(
                other.get("revision") != revision
                for other in plan["steps"].values()
                if other["state"] in {"completed", *ACTIVE} and other["role"] in CHECK_ROLES
            ):
                continue
            attempts = step.get("attempts") or []
            terminal = attempts[-1].get("terminal") if attempts and step["role"] == "worker" else None
            if terminal and (not terminal.get("identity") or terminal.get("delivery_status") in {"uncertain", "released"}
                             or terminal.get("provider") not in {None, step.get("provider")}):
                terminal = None
            attempt = uuid4().hex
            job = _job(directory, root, task, step_id, step, attempt, revision)
            task = mutate(state, task_id, task["version"], uuid4().hex, {
                "type": "step_reserved",
                "payload": {"step_id": step_id, "attempt_id": attempt, "revision": revision,
                            "provider": step.get("provider"), "model": step.get("model"), "selection": selection},
            })
            active.append(step)
            jobs.append((job, terminal))
    if jobs:
        with ThreadPoolExecutor(max_workers=len(jobs)) as executor:
            futures = [executor.submit(_launch, state, root, adapter, job, terminal) for job, terminal in jobs]
            for future in futures:
                future.result()
    return load(state, task_id)


def diff_changed(root, step):
    scope = step["owned_paths"] if step["role"] == "worker" else ()
    return fingerprint(Path(root), scope) != step["revision"]


def collect(state, task_id, step_id, adapter):
    task = load(state, task_id)
    root = _root(task)
    directory = task_dir(state, task_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", step_id):
        raise ValueError("invalid step ID")
    step = task["steps"][step_id]
    if step["state"] == "completed":
        return task
    if step["state"] not in ACTIVE or not step.get("terminal"):
        raise Blocked("step has no confirmed terminal")
    if step["terminal"].get("no_terminal"):
        observation = {"status": "failed", "confirmed": True, "cause": "terminal_disconnected"}
    elif adapter is None:
        raise Blocked("collect needs a Herdr backend to inspect the terminal")
    else:
        observation = adapter.inspect(step["terminal"])
    if observation["status"] == "failed" and observation.get("confirmed"):
        with workspace_lock(state, root):
            latest = load(state, task_id)
            current = latest["steps"][step_id]
            if current["attempt_id"] != step["attempt_id"]:
                raise Conflict("attempt changed during inspection")
            if current["state"] not in ACTIVE:
                return latest
            if diff_changed(root, step):
                return _mutate(state, task_id, "step_launched", step_id=step_id, attempt_id=step["attempt_id"],
                               terminal=step["terminal"], state="uncertain")
            return _mutate(state, task_id, "failure_recorded", step_id=step_id, attempt_id=step["attempt_id"],
                           cause=classify_failure(observation), release_terminal=True)
    if observation["status"] != "complete":
        if observation["status"] == "unknown" and step["state"] == "running":
            with workspace_lock(state, root):
                latest = load(state, task_id)
                current = latest["steps"][step_id]
                if current["attempt_id"] == step["attempt_id"] and current["state"] == "running":
                    return _mutate(state, task_id, "step_launched", step_id=step_id,
                                   attempt_id=step["attempt_id"], terminal=step["terminal"], state="uncertain")
                return latest
        return task
    attempt = step["attempt_id"]
    group = "workers" if step["role"] == "worker" else "checks"
    relative = str(Path(group, step_id, attempt, "report.md"))
    path = artifact_path(directory, relative)
    with workspace_lock(state, root):
        latest = load(state, task_id)
        if latest["steps"][step_id]["attempt_id"] != attempt:
            raise Conflict("attempt changed during inspection")
        if latest["steps"][step_id]["state"] == "completed":
            return latest
        try:
            raw = path.read_bytes()
            report = parse_report(raw, require_markers=True)
        except (OSError, ValueError) as error:
            return _mutate(state, task_id, "failure_recorded", step_id=step_id, attempt_id=attempt,
                           cause="implementation", detail=f"Invalid role report: {error}", release_terminal=True)
        expected = {"task_id": task_id, "step_id": step_id, "attempt_id": attempt,
                    "revision": step["revision"], "scope": step["scope"]}
        if any(key not in report or report[key] != value for key, value in expected.items()):
            return _mutate(state, task_id, "failure_recorded", step_id=step_id, attempt_id=attempt,
                           cause="implementation", detail="Report identity does not match attempt")
        current = fingerprint(root, step["owned_paths"] if step["role"] == "worker" else ())
        if report.get("output_revision", report["revision"]) != current or step["role"] != "worker" and current != report["revision"]:
            _mutate(state, task_id, "failure_recorded", step_id=step_id, attempt_id=attempt,
                    cause="verification", detail="Worktree changed since report")
            raise Conflict("worktree changed since report")
        evidence = report.get("evidence") or []
        if not isinstance(evidence, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("id"), str)
            or type(item.get("passed")) is not bool
            or item.get("revision") not in (step["revision"], current)
            for item in evidence
        ):
            return _mutate(state, task_id, "failure_recorded", step_id=step_id, attempt_id=attempt,
                           cause="implementation", detail="Invalid report evidence")
        identity = step["terminal"]["identity"]
        if step["role"] in CHECK_ROLES and any(
            other.get("terminal") and other["terminal"].get("identity") == identity
            for key, other in latest["steps"].items() if key != step_id
        ):
            _mutate(state, task_id, "failure_recorded", step_id=step_id, attempt_id=attempt,
                    cause="verification", detail="Independent check reused terminal")
            raise Conflict("independent check reused terminal")
        evidence = [{**item, "role": step["role"], "actor": identity} for item in evidence]
        return _mutate(state, task_id, "report_collected", step_id=step_id, attempt_id=attempt,
                       report_path=relative, report_hash=hashlib.sha256(raw).hexdigest(),
                       revision=step["revision"], output_revision=current, evidence=evidence)


def parse_report(raw, *, require_markers=False):
    text = raw.decode("utf-8").strip()
    markers = list(re.finditer(r"^REPORT_JSON_(BEGIN|END)[ \t]*\r?$", text, re.M))
    if markers or require_markers:
        if [marker[1] for marker in markers] != ["BEGIN", "END"]:
            raise ValueError("report must contain exactly one REPORT_JSON_BEGIN/REPORT_JSON_END block")
        text = text[markers[0].end():markers[1].start()].strip()
    fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", text, re.I | re.S)
    if fence:
        text = fence[1]
    report = json.loads(text)
    if not isinstance(report, dict):
        raise ValueError("report must be a JSON object")
    return report
