from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4


class Conflict(ValueError):
    pass


class Blocked(ValueError):
    pass


LANES = ("instant", "fast", "standard", "complex", "critical")
TERMINAL = {"completed", "failed", "cancelled"}
TRANSITIONS = {
    "created": {"investigating", "planning", "ready"},
    "investigating": {"planning", "ready"},
    "planning": {"investigating", "ready"},
    "ready": {"implementing", "checking"},
    "implementing": {"checking", "fixing"},
    "checking": {"fixing"},
    "fixing": {"implementing", "checking"},
    "blocked": set(),
}
PLAN_CHECKS = {
    "packet", "mini_spec", "spec", "plan", "dependency_plan", "investigation", "architecture",
    "reproduction", "root_cause", "alternatives_ruled_out", "regression_check",
}
WORKSPACE_FIELDS = ("id", "session", "project", "git_common_dir", "worktree", "branch", "base", "revision")


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def file_lock(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def ledger_lock(state_dir):
    return file_lock(Path(state_dir) / "ledger.lock")


def task_dir(state, task_id):
    if not isinstance(task_id, str) or not re.fullmatch(r"flow-[a-f0-9]{32}", task_id):
        raise ValueError("invalid task ID")
    root = Path(state) / "tasks"
    path = root / task_id
    if path.resolve() != Path(state).resolve() / "tasks" / task_id:
        raise ValueError("invalid task directory")
    return path


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def write_task(directory, task):
    atomic_write(directory / "task.json", json.dumps(task, ensure_ascii=False, allow_nan=False) + "\n")


def _create(state, request, task_id, reopened=False):
    lane = request.get("lane", request.get("initial_lane", "standard"))
    if lane not in LANES:
        raise ValueError("invalid lane")
    workspace = {key: request.get("workspace", {}).get(key) for key in WORKSPACE_FIELDS}
    acceptance = request.get("acceptance", [])
    if any(not isinstance(item, dict) or not item.get("id") or not item.get("check") for item in acceptance):
        raise ValueError("invalid acceptance")
    stamp = now()
    task = {
        "schema": 1, "task_id": task_id, "version": 1, "workspace": workspace,
        "source_revision": request.get("source_revision") if reopened else workspace["revision"],
        "request": "request.md", "acceptance": acceptance, "task_type": request.get("task_type"),
        "difficulty": request.get("difficulty"), "risk": request.get("risk", []),
        "initial_lane": lane, "lane": lane, "escalations": [], "phase": "created",
        "owner": request.get("owner", "lead"), "steps": {},
        "policy_facts": {key: request[key] for key in ("scope", "architectural_impact", "deliverable", "runtime", "ui", "checks") if key in request}, "decisions": [], "blockers": [],
        "artifacts": {}, "failures": [], "evidence": [], "retry_count": 0, "fallback_count": 0,
        "handoff_count": 0, "created_at": stamp, "updated_at": stamp, "finished_at": None,
        "finish": None, "reopened": reopened, "operations": {},
    }
    directory = task_dir(state, task_id)
    directory.mkdir(mode=0o700, parents=True)
    directory.parent.chmod(0o700)
    source = request.get("request", "")
    if not isinstance(source, str):
        raise ValueError("request must be text")
    atomic_write(directory / "request.md", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", source))
    atomic_write(directory / "acceptance.md", "".join(f"- {item['id']}: {item['check']}\n" for item in acceptance))
    write_task(directory, task)
    sync_dir(directory.parent)
    return task


def create(state, request):
    return _create(state, request, "flow-" + uuid4().hex)


def load(state, task_id):
    path = task_dir(state, task_id) / "task.json"
    if path.is_symlink():
        raise ValueError("invalid task record")
    task = json.loads(path.read_text(encoding="utf-8"))
    if task.get("schema") != 1 or task.get("task_id") != task_id:
        raise ValueError("unsupported or mismatched task record")
    return task


def artifact_path(directory, value):
    if not isinstance(value, str) or not value:
        raise ValueError("invalid artifact path")
    relative = Path(value)
    path = directory / relative
    if relative.is_absolute() or ".." in relative.parts or not path.resolve().is_relative_to(directory.resolve()) or path.resolve() == directory.resolve():
        raise ValueError("artifact must be inside task directory")
    return path


def _source_unchanged(task):
    if any(step["role"] == "worker" for step in task["steps"].values()):
        return False
    paths = {task["workspace"].get(key) for key in ("project", "worktree")} - {None}
    if not paths:
        return True
    from worktree import fingerprint

    return all(fingerprint(Path(path)) == task.get("source_revision") for path in paths)


def policy_facts(task):
    facts = {**task.get("policy_facts", {}), "task_type": task["task_type"]}
    if facts.get("deliverable") and not _source_unchanged(task):
        del facts["deliverable"]
    return facts


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _operation(task, expected_version, operation_id, event):
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise ValueError("operation ID required")
    previous = task["operations"].get(operation_id)
    if previous:
        if previous["digest"] != _digest(event):
            raise Conflict("operation ID already used")
    elif type(expected_version) is not int or expected_version != task["version"]:
        raise Conflict("stale task version")
    return previous


def _save(directory, task, operation_id, event, **result):
    task["version"] += 1
    task["updated_at"] = now()
    task["operations"][operation_id] = {"digest": _digest(event), **result}
    write_task(directory, task)


def _plan(payload):
    steps = payload["steps"]
    if not isinstance(steps, dict):
        raise ValueError("steps must be keyed by ID")
    if any(not isinstance(key, str) or not key for key in steps):
        raise ValueError("invalid step ID")
    fields = ("role", "owner", "scope", "owned_paths", "allowed_interfaces", "dependencies",
              "requirement_ids", "checks", "provider", "model")
    return {
        key: {**{field: step.get(field) for field in fields},
              "state": "pending", "attempt_id": None, "terminal": None, "revision": None,
              "report_path": None, "report_hash": None, "started_at": None, "finished_at": None,
              "evidence": [], "attempts": [], "operational_retries": 0,
              "requested_provider": step.get("provider"), "requested_model": step.get("model")}
        for key, step in steps.items()
    }


def _step_event(task, directory, event, payload):
    step_id, attempt = payload["step_id"], payload["attempt_id"]
    step = task["steps"][step_id]
    status = step["state"]
    if not isinstance(attempt, str) or not attempt:
        raise ValueError("attempt ID required")
    if event != "step_reserved" and attempt != step["attempt_id"]:
        raise Conflict("stale step attempt")
    if event == "step_reserved" and status == "pending":
        if not payload.get("revision"):
            raise ValueError("revision required")
        step.update(state="reserved", attempt_id=attempt, revision=payload["revision"],
                    provider=payload.get("provider", step["provider"]), model=payload.get("model", step["model"]),
                    started_at=now(), finished_at=None, terminal=None, report_path=None, report_hash=None)
        selection = payload.get("selection")
        if selection:
            step["selection"] = selection
            if selection["fallback"]:
                task["fallback_count"] += 1
    elif event == "step_launched" and status in {"reserved", "running", "uncertain"}:
        step.update(state=payload.get("state", "running"), terminal=payload["terminal"])
        if step["state"] not in {"running", "uncertain"}:
            raise ValueError("invalid delivery state")
    elif event == "report_collected" and status in {"running", "reserved", "uncertain"}:
        report = artifact_path(directory, payload["report_path"])
        checksum = hashlib.sha256(report.read_bytes()).hexdigest()
        if payload["report_hash"] != checksum or payload["revision"] != step["revision"]:
            raise Conflict("stale report")
        step.update(state="completed", report_path=payload["report_path"], report_hash=checksum, finished_at=now(),
                    output_revision=payload.get("output_revision", step["revision"]))
        task["artifacts"][f"report:{step_id}:{attempt}"] = payload["report_path"]
        if payload.get("evidence"):
            step["evidence"].extend(payload["evidence"])
    elif event == "check_recorded" and status == "completed":
        if payload["revision"] != step["revision"] or payload.get("report_hash") != step["report_hash"]:
            raise Conflict("stale check")
        step["evidence"].append(payload["evidence"])
    elif event == "retry_scheduled" and status in {"failed", "completed"}:
        decision = retry_decision(task, step_id, payload["cause"])
        if not decision["retry"] or decision["reassess"] and not payload.get("changed_approach"):
            raise Blocked("retry unavailable or reassessment required")
        step["attempts"].append({key: step[key] for key in ("attempt_id", "revision", "terminal", "report_path", "report_hash", "evidence")})
        step.update(state="pending", evidence=[])
        if decision["operational"]:
            step["operational_retries"] += 1
        task["retry_count"] += 1
    elif event == "fallback_selected" and status == "pending":
        identity = [payload["provider"], payload.get("model")]
        fallbacks = step.setdefault("fallbacks", [])
        if identity in fallbacks:
            raise Conflict("fallback already attempted")
        fallbacks.append(identity)
        step.update(provider=identity[0], model=identity[1])
        task["fallback_count"] += 1
    else:
        raise Conflict("invalid step transition")


def _apply(task, directory, event):
    kind, payload = event["type"], event.get("payload", {})
    phase = task["phase"]
    if kind == "plan_set" and phase in {"created", "investigating", "planning", "ready"}:
        if any(step["state"] != "pending" for step in task["steps"].values()):
            raise Conflict("plan already started")
        task["steps"] = _plan(payload)
        task["plan_revision"] = _digest(payload)
    elif kind == "worktree_bound":
        if any(step["state"] in {"reserved", "running", "uncertain"} for step in task["steps"].values()):
            raise Blocked("task has active steps")
        current = payload.get("path")
        if current is not None and not Path(current).is_absolute():
            raise ValueError("worktree must be absolute")
        task["workspace"].update(worktree=current, revision=payload["revision"])
    elif kind == "phase_changed":
        next_phase = payload["phase"]
        if next_phase not in TRANSITIONS.get(phase, set()) | {"blocked", "failed", "cancelled"}:
            raise Conflict("invalid phase transition")
        task["phase"] = next_phase
    elif kind == "cancelled":
        task["phase"] = "cancelled"
        for step in task["steps"].values():
            if step["state"] in {"running", "reserved", "uncertain"}:
                step.update(state="cancelled", finished_at=now())
    elif kind == "lane_escalated":
        lane = payload["lane"]
        if lane not in LANES or LANES.index(lane) <= LANES.index(task["lane"]) or not payload.get("reason"):
            raise ValueError("escalation must raise lane and include a reason")
        from policy import normalize_risk

        risk = normalize_risk([*task["risk"], *payload.get("risk", [])])
        if risk and lane != "critical":
            raise ValueError("risk requires the critical lane")
        task.update(lane=lane, risk=risk)
        task["escalations"].append({**payload, "at": now()})
    elif kind in {"decision_recorded", "blocker_recorded"}:
        field = "decisions" if kind == "decision_recorded" else "blockers"
        task[field].append({**payload, "at": now()})
    elif kind == "artifact_registered":
        artifact_path(directory, payload["path"])
        task["artifacts"][payload.get("id", payload["path"])] = payload["path"]
    elif kind == "handoff_recorded":
        task["handoff_count"] += 1
        task["decisions"].append({**payload, "at": now(), "type": kind})
    elif kind == "step_abandoned":
        step = task["steps"][payload["step_id"]]
        terminal = step.get("terminal")
        if step["state"] != "uncertain" and (step["state"] != "reserved" or terminal is not None):
            raise Blocked("abandon requires an uncertain launch or a reservation without a terminal; use task resume first")
        step.update(state="failed", finished_at=now())
        if terminal is not None:
            terminal["delivery_status"] = "released"
        task["failures"].append({**payload, "attempt_id": step["attempt_id"], "cause": "terminal_disconnected",
                                 "detail": "Lead abandoned uncertain terminal", "at": now()})
    elif kind == "failure_recorded":
        step_id = payload.get("step_id")
        if step_id is not None:
            step = task["steps"][step_id]
            if step["attempt_id"] != payload["attempt_id"]:
                raise Conflict("stale failure")
            step["state"] = "failed"
            step["finished_at"] = now()
            if payload.get("release_terminal") and step.get("terminal"):
                step["terminal"]["delivery_status"] = "released"
        task["failures"].append({**payload, "at": now()})
    elif kind == "check_recorded" and "step_id" not in payload:
        from policy import lead_can_record, required_checks
        from worktree import fingerprint

        check, detail = payload["check"], payload["detail"]
        facts = policy_facts(task)
        rules = {"lane": task["lane"], "facts": facts}
        allowed = {entry["id"] for entry in required_checks(rules) if lead_can_record(entry)}
        if check not in allowed or not isinstance(detail, str) or not detail.strip():
            raise ValueError("a required Lead check and non-empty detail are required")
        workspace = task["workspace"]
        revision = fingerprint(Path(workspace.get("worktree") or workspace["project"]))
        item = {"id": check, "role": "lead", "passed": True, "revision": revision,
                "actor": task["owner"], "detail": detail.strip()}
        if check in PLAN_CHECKS and task.get("plan_revision"):
            item["plan_revision"] = task["plan_revision"]
        task.setdefault("evidence", []).append(item)
    elif kind == "role_evidence_imported":
        task.setdefault("evidence", []).extend(payload["evidence"])
    elif kind == "reconciled":
        observations = payload.get("observations", payload)
        task.update(reconcile(task, observations))
    elif kind in {"step_reserved", "step_launched", "report_collected", "check_recorded", "retry_scheduled", "fallback_selected"}:
        _step_event(task, directory, kind, payload)
    else:
        raise ValueError(f"unsupported event: {kind}")
    if task["phase"] in TERMINAL:
        task["finished_at"] = now()


def mutate(state, task_id, expected_version, operation_id, event):
    directory = task_dir(state, task_id)
    if not (directory / "task.json").is_file():
        raise FileNotFoundError(task_id)
    with file_lock(directory / "task.lock"):
        task = load(state, task_id)
        previous = _operation(task, expected_version, operation_id, event)
        if previous:
            return load(state, previous["linked"]) if previous.get("linked") else task
        if task["phase"] in TERMINAL:
            if event["type"] != "reopened":
                raise Conflict("terminal task requires reopening")
            linked = "flow-" + _digest([task_id, operation_id])[:32]
            try:
                reopened = load(state, linked)
            except FileNotFoundError:
                request = {**task, "request": (directory / "request.md").read_text(encoding="utf-8")}
                reopened = _create(state, request, linked, reopened=task_id)
            _save(directory, task, operation_id, event, linked=linked)
            return reopened
        if task["phase"] == "finish_pending":
            raise Conflict("finish already pending")
        _apply(task, directory, event)
        _save(directory, task, operation_id, event)
        return task


def _ledger_entry(task, stamp):
    roles = {step["role"]: step for step in task["steps"].values() if step["state"] == "completed"}
    worker = roles.get("worker", {})
    failed_rounds = {failure.get("attempt_id") for failure in task["failures"]
                     if failure.get("cause") in {"implementation", "review", "verification"} and failure.get("attempt_id")}
    return {
        "task_id": task["task_id"], "task_type": task["task_type"], "initial_lane": task["initial_lane"],
        "final_lane": task["lane"], "difficulty": task["difficulty"], "risk": task["risk"],
        "worker": worker.get("provider"), "reviewer": roles.get("reviewer", {}).get("provider"),
        "worker_model": worker.get("model"), "reviewer_model": roles.get("reviewer", {}).get("model"),
        "verifier_model": roles.get("verifier", {}).get("model"), "provider": worker.get("provider"),
        "wall_time": (datetime.fromisoformat(stamp) - datetime.fromisoformat(task["created_at"])).total_seconds(),
        "first_pass": not failed_rounds if worker else None, "fail_rounds": len(failed_rounds),
        "failure_reason": [failure.get("cause") for failure in task["failures"]],
        "retry_count": task["retry_count"], "fallback_count": task["fallback_count"],
        "handoff_count": task["handoff_count"], "lead_tokens": None, "total_tokens": None,
        "verification_level": None, "findings": None, "verdict": "pass", "reopened": bool(task["reopened"]),
        "escalation_reason": [entry["reason"] for entry in task["escalations"]],
        "timestamp": stamp, "date": stamp[:16].replace("T", " "), "tier": task["lane"],
    }


def _append_once(ledger, row):
    with ledger_lock(ledger.parent):
        existed = ledger.exists()
        with ledger.open("a+", encoding="utf-8") as handle:
            handle.seek(0)
            matches = []
            for line in handle:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and entry.get("task_id") == row["task_id"]:
                    matches.append(entry)
            if matches and matches != [row]:
                raise Conflict("conflicting ledger entry")
            if not matches:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        if not existed:
            sync_dir(ledger.parent)


def finish(state, task_id, expected_version, operation_id, revision, *, ledger, authorize=None):
    from policy import can_finish, evaluate

    directory = task_dir(state, task_id)
    if not (directory / "task.json").is_file():
        raise FileNotFoundError(task_id)
    event = {"type": "finish", "revision": revision, "ledger": str(Path(ledger).resolve())}
    with file_lock(directory / "task.lock"):
        task = load(state, task_id)
        journal = task["finish"]
        if journal and task["phase"] in {"finish_pending", "completed"}:
            if journal["event"] != event:
                raise Conflict("finish in progress or already recorded")
            if task["phase"] == "completed":
                return task
        else:
            _operation(task, expected_version, operation_id, event)
            if task["phase"] != "checking":
                raise Blocked("task must be checking before finish")
            project = task["workspace"].get("worktree") or task["workspace"].get("project")
            if project:
                from worktree import fingerprint

                if fingerprint(Path(project)) != revision:
                    raise Conflict("workspace changed")
            for step in task["steps"].values():
                if step["state"] in {"reserved", "running", "uncertain"}:
                    raise Blocked("active step prevents finish")
                if step.get("report_path"):
                    path = artifact_path(directory, step["report_path"])
                    if hashlib.sha256(path.read_bytes()).hexdigest() != step["report_hash"]:
                        raise Conflict("report changed")
            facts = {**policy_facts(task),
                     "difficulty": task["difficulty"], "risk": task["risk"]}
            if task["lane"] == "fast":
                facts.setdefault("scope", "local")
            rules = evaluate(facts)
            if LANES.index(rules["lane"]) > LANES.index(task["lane"]):
                raise Blocked("task requires lane escalation")
            rules["lane"] = task["lane"]
            completed = [step for step in task["steps"].values() if step["state"] == "completed"]
            evidence = [
                {**item, "revision": revision if item["plan_revision"] == task.get("plan_revision") else None}
                if item.get("plan_revision") else item
                for item in task.get("evidence", [])
            ]
            for step in completed:
                if project and step["role"] == "worker" and step.get("output_revision"):
                    if fingerprint(Path(project), step.get("owned_paths") or ()) != step["output_revision"]:
                        raise Conflict("worker-owned files changed after report")
                    evidence.extend({**item, "revision": revision} for item in step["evidence"]
                                    if item.get("revision") in {step["revision"], step["output_revision"]})
                elif step["role"] in {"investigator", "arch", "planner", "lead"}:
                    historical = {"reproduction", "root_cause", "alternatives_ruled_out", "regression_check",
                                  "investigation", "architecture", "dependency_plan", "mini_spec", "spec", "packet", "rollback"}
                    evidence.extend({**item, "revision": revision}
                                    if item.get("id") in historical and item.get("revision") == step["revision"] else item
                                    for item in step["evidence"])
                else:
                    evidence.extend(step["evidence"])
            actors = {item["actor"] for item in evidence if item.get("role") == "worker" and item.get("actor")} | {
                actor
                for step in completed if step["role"] == "worker"
                for actor in (step.get("owner"), (step.get("terminal") or {}).get("identity"))
                if actor
            }
            if not can_finish(rules, {"evidence": evidence, "implementation_actors": actors}, revision):
                raise Blocked("current required evidence is incomplete")
            journal = {"event": event, "operation_id": operation_id, "row": _ledger_entry(task, now())}
            task.update(phase="finish_pending", finish=journal)
            _save(directory, task, operation_id, event)
        _append_once(Path(ledger), journal["row"])
        task.update(phase="completed", finished_at=journal["row"]["timestamp"])
        _save(directory, task, journal["operation_id"], event)
        return task


def retention(state, *, dry_run=True, authorized=False):
    if not dry_run and not authorized:
        raise Blocked("artifact cleanup requires authorization")
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    removed = []
    for record in sorted((Path(state) / "tasks").glob("flow-*/task.json")):
        task_id = record.parent.name
        task = load(state, task_id)
        if task["phase"] != "completed" or datetime.fromisoformat(task["finished_at"]) >= cutoff:
            continue
        candidates = []
        for relative in task["artifacts"].values():
            path = artifact_path(record.parent, relative)
            if Path(relative).parts[0] in {"research", "workers", "checks"} and path.is_file() and not path.is_symlink():
                candidates.append(path)
        if not dry_run:
            with file_lock(record.parent / "task.lock"):
                for path in candidates:
                    path.unlink(missing_ok=True)
        removed.extend(str(path) for path in candidates)
    return removed


CAUSES = {
    "quota", "rate_limit", "timeout", "provider_unavailable", "terminal_disconnected",
    "environment", "dependency", "implementation", "specification", "architecture",
    "review", "verification", "missing_information", "permission", "unknown",
}
OPERATIONAL = {"quota", "rate_limit", "timeout", "provider_unavailable", "terminal_disconnected"}


def classify_failure(evidence):
    supplied = str(evidence.get("cause", "")).lower().replace(" ", "_")
    if supplied in CAUSES:
        return supplied
    status = evidence.get("status_code")
    message = str(evidence.get("error", evidence.get("message", ""))).lower()
    patterns = (
        ("permission", ("permission denied", "access denied", "unauthorized", "forbidden")),
        ("quota", ("quota", "insufficient credits")),
        ("rate_limit", ("rate limit", "too many requests")),
        ("timeout", ("timeout", "timed out", "deadline exceeded")),
        ("terminal_disconnected", ("terminal disconnected", "lost terminal")),
        ("provider_unavailable", ("provider unavailable", "service unavailable")),
        ("dependency", ("dependency", "no module named")),
        ("environment", ("environment", "command not found")),
    )
    for cause, tokens in patterns:
        if any(token in message for token in tokens):
            return cause
    if status in {401, 403}:
        return "permission"
    if status == 429:
        return "rate_limit"
    if status in {502, 503, 504}:
        return "provider_unavailable"
    return "unknown"


def retry_decision(task, step_id, cause):
    step = task["steps"][step_id]
    operational = cause in OPERATIONAL
    failures = [failure for failure in task["failures"] if failure.get("step_id") == step_id]
    same_cause = {failure.get("attempt_id") for failure in failures if failure.get("cause") == cause}
    rounds = {failure.get("attempt_id") for failure in failures
              if failure.get("cause") not in OPERATIONAL | {"permission"}}
    retries = step.get("operational_retries", 0)
    reassess = len(same_cause) >= 2
    retry = (retries < 2 if operational else len(rounds) < 3)
    retry = retry and cause not in {"permission", "unknown", "missing_information"}
    retry = retry and step.get("state") not in {"running", "reserved", "uncertain"}
    return {
        "retry": retry, "reassess": reassess, "operational": operational,
        "delay_seconds": 2 ** retries if operational and retry else None,
        "route": {"implementation": step.get("owner") or "worker", "review": step.get("owner") or "worker",
                  "verification": step.get("owner") or "worker", "specification": "planner",
                  "architecture": "arch", "missing_information": "scout"}.get(cause),
        "cause": cause,
    }


def reconcile(task, observations):
    from copy import deepcopy

    result = deepcopy(task)
    workspace = result["workspace"]
    for key, value in observations.get("workspace", {}).items():
        if key in WORKSPACE_FIELDS and key != "revision" and value != workspace.get(key):
            raise Conflict(f"workspace identity changed: {key}")
    revision = observations.get("revision", workspace.get("revision"))
    previous_revision = workspace.get("revision")
    terminals = observations.get("terminals", {})
    report_hashes = observations.get("report_hashes", {})
    for step_id, step in result["steps"].items():
        status = step["state"]
        if status in {"running", "reserved", "uncertain"}:
            observed = terminals.get(step_id, {})
            if observed.get("status") == "running":
                step["state"] = "running"
            elif observed.get("status") == "failed" and observed.get("confirmed"):
                if observed.get("diff_changed", revision != previous_revision) or observations.get("unreported_work"):
                    step["state"] = "uncertain"
                else:
                    step.update(state="failed", finished_at=now())
                    if step.get("terminal"):
                        step["terminal"]["delivery_status"] = "released"
            else:
                step["state"] = "uncertain"
        elif status == "completed":
            checked_revision = step["role"] in {"reviewer", "verifier", "checker", "tester"}
            changed_report = step_id in report_hashes and report_hashes[step_id] != step.get("report_hash")
            if changed_report or (checked_revision and step.get("revision") != revision):
                step.update(state="pending", evidence=[], report_hash=None, report_path=None, finished_at=None)
    workspace["revision"] = revision
    if observations.get("unreported_work") or any(step["state"] == "uncertain" for step in result["steps"].values()):
        if result["phase"] != "blocked":
            result["blocked_from"] = result["phase"]
        result["phase"] = "blocked"
    elif result["phase"] == "blocked" and observations.get("resume"):
        result["phase"] = result.pop("blocked_from", "ready")
    return result


def resume(state, task_id, expected_version, operation_id, observations):
    task = load(state, task_id)
    journal = task["finish"]
    if task["phase"] == "finish_pending":
        event = journal["event"]
        return finish(state, task_id, expected_version, journal["operation_id"], event["revision"],
                      ledger=Path(event["ledger"]))
    observations = dict(observations)
    directory = task_dir(state, task_id)
    project = task["workspace"].get("worktree") or task["workspace"].get("project")
    if project:
        from worktree import fingerprint, inspect

        workspace = inspect(Path(project))
        known_common_dir = task["workspace"].get("git_common_dir")
        if known_common_dir and workspace["git_common_dir"] != known_common_dir:
            raise Conflict("Git common directory changed")
        known_root = task["workspace"].get("worktree")
        if known_root and workspace["project"] != str(Path(known_root).resolve()):
            raise Conflict("worktree root changed")
        observations["revision"] = fingerprint(Path(project))
    hashes = {}
    for step_id, step in task["steps"].items():
        if step.get("report_path"):
            path = artifact_path(directory, step["report_path"])
            hashes[step_id] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    observations["report_hashes"] = hashes
    return mutate(state, task_id, expected_version, operation_id,
                  {"type": "reconciled", "payload": {"observations": observations}})
