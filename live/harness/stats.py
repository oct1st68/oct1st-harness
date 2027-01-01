import statistics

MIN_SAMPLES = 20
POLICY_VERSION = "stats-1"
TIER_LANES = {"small": "fast", "normal": "standard", "risky": "critical"}
VERIFIED_LEVELS = {"verified", "verified_product", "product", "integration", "regression"}
ACTIVE_PHASES = {"created", "investigating", "planning", "ready", "implementing", "checking",
                 "reviewing", "verifying", "fixing", "repairing"}
CAUSES = ("quota", "rate_limit", "timeout", "provider_unavailable", "terminal_disconnected", "environment",
          "dependency", "implementation", "specification", "architecture", "review", "verification",
          "missing_information", "permission", "unknown")
NONE_VALUES = {"", "none", "null", "-", "n/a", "na"}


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


def cause_of(row):
    for key in ("failure_reason", "failure_cause", "cause"):
        word = str(row.get(key) or "").strip().lower()
        if word in NONE_VALUES:
            continue
        return word.replace(" ", "_")
    return ""


def lane_of(row):
    for key in ("final_lane", "lane", "initial_lane"):
        lane = str(row.get(key) or "").strip().lower()
        if lane:
            return lane
    return TIER_LANES.get(str(row.get("tier") or "").strip().lower(), "unknown")


def model_of(row):
    for key in ("worker_model", "worker"):
        model = str(row.get(key) or "").strip()
        if model:
            return model
    return "unknown"


def provider_of(row):
    provider = str(row.get("provider") or "").strip().lower()
    return provider or "unknown"


def _rate(part, whole):
    return round(part / whole, 3) if whole else None


def _mean(values):
    return round(statistics.fmean(values), 2) if values else None


def _median(values):
    return round(statistics.median(values), 2) if values else None


def _metrics(rows):
    rounds, findings, wall, lead, total = [], [], [], [], []
    first_known = first_passed = fallback_known = fallback_tasks = 0
    reopened = verified_known = verified = 0
    causes, verdicts = {}, {"pass": 0, "fail": 0, "unknown": 0}
    active = blocked = 0
    for row in rows:
        value = number(row.get("fail_rounds"))
        if value is not None:
            rounds.append(value)
        value = number(row.get("findings"))
        if value is not None:
            findings.append(value)
        value = number(row.get("wall_time"))
        if value is None:
            value = number(row.get("wall_seconds"))
        if value is not None:
            wall.append(value)
        value = number(row.get("lead_tokens"))
        if value is not None:
            lead.append(value)
        value = number(row.get("total_tokens"))
        if value is not None:
            total.append(value)
        passed = flag(row.get("first_pass"))
        if passed is not None:
            first_known += 1
            first_passed += 1 if passed else 0
        value = number(row.get("fallback_count"))
        if value is not None:
            fallback_known += 1
            fallback_tasks += 1 if value > 0 else 0
        if flag(row.get("reopened")):
            reopened += 1
        level = str(row.get("verification_level") or "").strip().lower()
        label = str(row.get("label") or "").strip().lower()
        if level:
            verified_known += 1
            verified += 1 if level in VERIFIED_LEVELS else 0
        elif label:
            verified_known += 1
            verified += 1 if label in ("verified", "đã kiểm") else 0
        cause = cause_of(row)
        if cause:
            causes[cause] = causes.get(cause, 0) + 1
        verdict = str(row.get("verdict") or "").strip().lower()
        verdicts[verdict if verdict in ("pass", "fail") else "unknown"] += 1
        phase = str(row.get("phase") or row.get("status") or "").strip().lower()
        blocked += 1 if phase == "blocked" else 0
        active += 1 if phase in ACTIVE_PHASES else 0
    return {
        "tasks": len(rows),
        "verdicts": verdicts,
        "first_pass": {"known": first_known, "passed": first_passed, "rate": _rate(first_passed, first_known)},
        "fail_rounds": {"known": len(rounds), "total": int(sum(rounds)), "positive": sum(1 for v in rounds if v > 0),
                        "mean": _mean(rounds), "median": _median(rounds)},
        "findings": {"known": len(findings), "total": int(sum(findings))},
        "wall_time": {"known": len(wall), "mean": _mean(wall), "median": _median(wall)},
        "fallback": {"known": fallback_known, "tasks": fallback_tasks, "rate": _rate(fallback_tasks, fallback_known)},
        "reopened": {"count": reopened, "rate": _rate(reopened, len(rows))},
        "verified": {"known": verified_known, "verified": verified, "rate": _rate(verified, verified_known)},
        "tokens": {"lead": {"known": len(lead), "median": _median(lead)},
                   "total": {"known": len(total), "median": _median(total)}},
        "causes": dict(sorted(causes.items())),
        "active": active,
        "blocked": blocked,
    }


def _group_key(row, group_by):
    if group_by == "lane":
        return lane_of(row)
    if group_by in ("model", "worker"):
        return model_of(row)
    if group_by in ("provider", "engine"):
        return provider_of(row)
    if group_by in ("cause", "failure_reason"):
        return cause_of(row) or "none"
    key = str(row.get(group_by) or "").strip().lower()
    return key or "unknown"


GROUPABLE = ("lane", "model", "worker", "provider", "engine", "cause", "failure_reason",
             "task_type", "difficulty", "risk", "verdict", "verification_level")


def _grouped(rows, group_by):
    groups = {}
    for row in rows:
        groups.setdefault(_group_key(row, group_by), []).append(row)
    return {key: groups[key] for key in sorted(groups)}


def aggregate(rows, *, group_by=None):
    rows = [row for row in (rows or ()) if isinstance(row, dict)]
    if group_by is not None and group_by not in GROUPABLE:
        raise ValueError(f"unknown group_by: {group_by}")
    return {
        "policy_version": POLICY_VERSION,
        "group_by": group_by,
        "rows": len(rows),
        "threshold": MIN_SAMPLES,
        "overall": _metrics(rows),
        "groups": {key: _metrics(group) for key, group in _grouped(rows, group_by).items()} if group_by else {},
    }


def _suggestion(kind, subject, samples, value, baseline, reason):
    return {"kind": kind, "subject": subject, "samples": samples, "threshold": MIN_SAMPLES,
            "value": value, "baseline": baseline, "reason": reason, "association": True,
            "policy_version": POLICY_VERSION}


def suggest(rows):
    rows = [row for row in (rows or ()) if isinstance(row, dict)]
    if len(rows) < MIN_SAMPLES:
        return []
    overall = _metrics(rows)
    out = []
    baseline_rounds = overall["fail_rounds"]["median"]
    for model, group in _grouped(rows, "model").items():
        measured = _metrics(group)
        known = measured["first_pass"]["known"]
        rate = measured["first_pass"]["rate"]
        if known >= MIN_SAMPLES and rate is not None and rate < 0.8:
            out.append(_suggestion("low_first_pass", model, known, rate, overall["first_pass"]["rate"],
                                   "model cohort first pass rate is below 0.8; association only"))
        rounds = measured["fail_rounds"]["median"]
        if measured["fail_rounds"]["known"] >= MIN_SAMPLES and rounds is not None \
                and baseline_rounds is not None and rounds > baseline_rounds:
            out.append(_suggestion("fix_rounds", model, measured["fail_rounds"]["known"], rounds, baseline_rounds,
                                   "model cohort median fix rounds above the overall median; association only"))
    for provider, group in _grouped(rows, "provider").items():
        measured = _metrics(group)
        causes = measured["causes"]
        total_causes = sum(causes.values())
        for cause, kind in (("timeout", "provider_timeouts"), ("quota", "provider_quota")):
            count = causes.get(cause, 0)
            if total_causes >= MIN_SAMPLES and count / total_causes >= 0.25:
                out.append(_suggestion(kind, provider, total_causes, round(count / total_causes, 3), None,
                                       f"{cause} share of recorded causes; association only"))
        fallback = measured["fallback"]["rate"]
        if measured["fallback"]["known"] >= MIN_SAMPLES and fallback is not None and fallback >= 0.25:
            out.append(_suggestion("fallback_rate", provider, measured["fallback"]["known"], fallback, None,
                                   "share of tasks that fell back to another provider; association only"))
    overall_causes = overall["causes"]
    total_causes = sum(overall_causes.values())
    for cause in ("specification", "architecture", "missing_information"):
        count = overall_causes.get(cause, 0)
        if total_causes >= MIN_SAMPLES and count / total_causes >= 0.25:
            out.append(_suggestion("cause_share", cause, total_causes, round(count / total_causes, 3), None,
                                   "recorded failure cause concentration; association only"))
    reopened = overall["reopened"]["rate"]
    if reopened is not None and reopened >= 0.2:
        out.append(_suggestion("reopen_rate", "tasks", len(rows), reopened, None,
                               "share of finished work reopened; association only"))
    verified = overall["verified"]["rate"]
    if overall["verified"]["known"] >= MIN_SAMPLES and verified is not None and verified < 0.75:
        out.append(_suggestion("verification_gap", "tasks", overall["verified"]["known"], verified, None,
                               "share of work with recorded independent verification; association only"))
    return sorted(out, key=lambda item: (item["kind"], item["subject"]))
