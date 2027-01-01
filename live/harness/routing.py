import statistics

MIN_SAMPLES = 20
POLICY_VERSION = "routing-1"
DEFAULT_THRESHOLD = 80
DIFFICULTY = {"low": 0, "medium": 1, "high": 2}
ROLE_MODEL_FIELDS = {"worker": "worker_model", "reviewer": "reviewer_model", "verifier": "verifier_model"}


def number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def flag(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in ("true", "yes", "1", "pass", "passed", "verified"):
            return True
        if word in ("false", "no", "0", "fail", "failed"):
            return False
    return None


def risks(value):
    if value is None:
        return frozenset()
    if isinstance(value, str):
        parts = value.replace(";", ",").replace("|", ",").split(",")
        return frozenset(p.strip().lower() for p in parts if p.strip())
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(p).strip().lower() for p in value if str(p).strip())
    return frozenset()


def difficulty(value, default=0):
    return DIFFICULTY.get(str(value or "").strip().lower(), default)


def model_of(row, role):
    field = ROLE_MODEL_FIELDS.get(role)
    if field and isinstance(row.get(field), str) and row[field].strip():
        return row[field].strip()
    legacy = row.get(role)
    return legacy.strip() if isinstance(legacy, str) and legacy.strip() else ""


def cohort_of(row, role):
    return {
        "role": role,
        "task_type": str(row.get("task_type") or "").strip(),
        "difficulty": str(row.get("difficulty") or "").strip().lower(),
        "risk": tuple(sorted(risks(row.get("risk")))),
    }


def _exclusion(candidate, request, quota, unavailable, threshold):
    role = str(request.get("role") or "")
    declared_roles = candidate.get("roles")
    if declared_roles and role not in declared_roles:
        return "role"
    task_type = str(request.get("task_type") or "").strip()
    declared_types = candidate.get("task_types")
    if declared_types and task_type and task_type not in declared_types:
        return "task_type"
    max_difficulty = candidate.get("max_difficulty", "high")
    if difficulty(max_difficulty, 2) < difficulty(request.get("difficulty"), 0):
        return "difficulty"
    for name, needed in (request.get("needs") or {}).items():
        if needed and not candidate.get(name):
            return f"needs {name}"
    provider = str(candidate.get("provider") or "")
    if provider in unavailable:
        return "unavailable"
    used = number(quota.get(provider))
    if used is not None and used >= threshold:
        return "quota"
    if request.get("independent"):
        author = str(request.get("author") or "")
        if author and (author == provider or author == str(candidate.get("model") or "")):
            return "not independent"
        if candidate.get("independent") is False:
            return "not independent"
    return ""


def _history_stats(history, role, cohort):
    stats = {}
    for row in history or ():
        if not isinstance(row, dict) or cohort_of(row, role) != cohort:
            continue
        model = model_of(row, role)
        if not model:
            continue
        entry = stats.setdefault(model, {"samples": 0, "first_pass_known": 0, "first_pass": 0,
                                         "fail_rounds": [], "wall_time": []})
        entry["samples"] += 1
        passed = flag(row.get("first_pass"))
        if passed is not None:
            entry["first_pass_known"] += 1
            entry["first_pass"] += 1 if passed else 0
        rounds = number(row.get("fail_rounds"))
        if rounds is not None:
            entry["fail_rounds"].append(rounds)
        wall = number(row.get("wall_time"))
        if wall is None:
            wall = number(row.get("wall_seconds"))
        if wall is not None:
            entry["wall_time"].append(wall)
    return stats


def _rate(passed, known):
    return round(passed / known, 3) if known else None


def _median(values):
    return round(statistics.median(values), 2) if values else None


def _summary(entry):
    return {"samples": entry["samples"],
            "first_pass": _rate(entry["first_pass"], entry["first_pass_known"]),
            "median_fail_rounds": _median(entry["fail_rounds"]),
            "median_wall_time": _median(entry["wall_time"])}


def _rank(entry, index):
    summary = _summary(entry)
    first_pass = summary["first_pass"]
    rounds = summary["median_fail_rounds"]
    wall = summary["median_wall_time"]
    return (-(first_pass if first_pass is not None else 0.0),
            rounds if rounds is not None else float("inf"),
            wall if wall is not None else float("inf"), index)


def select(request, candidates, history=(), *, use_history=True):
    request = request or {}
    role = str(request.get("role") or "")
    threshold = number(request.get("threshold"))
    threshold = DEFAULT_THRESHOLD if threshold is None else threshold
    quota = request.get("quota") or {}
    unavailable = {str(p) for p in (request.get("unavailable") or ())}
    eligible, excluded = [], []
    for index, candidate in enumerate(candidates or ()):
        if not isinstance(candidate, dict) or not candidate.get("provider"):
            continue
        entry = {"provider": str(candidate["provider"]), "model": str(candidate.get("model") or ""), "order": index}
        reason = _exclusion(candidate, request, quota, unavailable, threshold)
        if reason:
            excluded.append({**entry, "reason": reason})
        else:
            eligible.append(entry)

    deferred, reassessment = [], False
    retry = request.get("retry") or {}
    count = number(retry.get("count"))
    repeated = str(retry.get("model") or "")
    if repeated and count is not None and count >= 2:
        repeated_entries = [e for e in eligible if e["model"] == repeated]
        if repeated_entries and len(repeated_entries) < len(eligible):
            eligible = [e for e in eligible if e not in repeated_entries] + repeated_entries
            deferred = [{**e, "reason": f"repeated failure: {retry.get('cause') or 'unknown'}"}
                        for e in repeated_entries]
            reassessment = True

    history_used, samples = False, {}
    cohort = cohort_of(request, role)
    if use_history and len(eligible) > 1:
        samples = _history_stats(history, role, cohort)
        enough = all(samples.get(e["model"], {}).get("samples", 0) >= MIN_SAMPLES for e in eligible)
        if enough:
            eligible.sort(key=lambda e: _rank(samples[e["model"]], e["order"]))
            history_used = True

    chosen = eligible[0] if eligible else None
    reasons = []
    if chosen:
        if history_used:
            reasons.append(f"history: {MIN_SAMPLES}+ measured outcomes per candidate in cohort")
        else:
            reasons.append("default order: insufficient measured history")
        if any(e["order"] < chosen["order"] for e in excluded):
            reasons.append("fallback after " + ", ".join(f"{e['provider']} {e['reason']}" for e in excluded
                                                          if e["order"] < chosen["order"]))
        if reassessment:
            reasons.append(f"reassessment after repeated {retry.get('cause') or 'unknown'} failure")
    else:
        reasons.append("no eligible provider" + (": " + ", ".join(f"{e['provider']} {e['reason']}" for e in excluded)
                                                  if excluded else ""))
    return {
        "role": role,
        "provider": chosen["provider"] if chosen else None,
        "model": chosen["model"] if chosen else None,
        "eligible": [{"provider": e["provider"], "model": e["model"]} for e in eligible],
        "excluded": [{"provider": e["provider"], "model": e["model"], "reason": e["reason"]} for e in excluded],
        "deferred": deferred,
        "fallback": bool(chosen) and chosen["order"] != 0,
        "reassessment": reassessment,
        "reason": "; ".join(reasons),
        "policy_version": POLICY_VERSION,
        "history": {"used": history_used, "threshold": MIN_SAMPLES, "cohort": cohort,
                    "samples": {e["model"] or e["provider"]: _summary(samples[e["model"]]) for e in eligible
                                if e["model"] in samples}},
    }
