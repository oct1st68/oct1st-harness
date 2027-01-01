from datetime import datetime, timezone


LANES = ("instant", "fast", "standard", "complex", "critical")
COORDINATED_SCOPES = ("multi-module", "public-interface", "multiple-workers", "architectural")
SCOPES = ("narrow", "local", *COORDINATED_SCOPES)
CRITICAL_RISKS = frozenset({
    "authentication", "authorization", "security", "migration",
    "data-loss", "money", "concurrency", "permissions", "difficult-rollback",
})
RISK_ALIASES = {
    "auth": "authentication", "login": "authentication", "access-control": "authorization",
    "credentials": "security", "secrets": "security", "secret": "security",
    "payment": "money", "payments": "money", "financial": "money",
    "migrations": "migration", "permission": "permissions",
}


def normalize_risk(values):
    if not isinstance(values, (list, tuple, set)):
        raise ValueError("risk must be a list")
    risk = set()
    for value in values:
        if not isinstance(value, str):
            raise ValueError("risk words must be text")
        word = value.strip().lower().replace("_", "-").replace(" ", "-")
        word = RISK_ALIASES.get(word, word)
        if word not in CRITICAL_RISKS:
            valid = ", ".join(sorted(CRITICAL_RISKS | RISK_ALIASES.keys()))
            raise ValueError(f"unknown risk: {value}. Valid risk words are {valid}")
        risk.add(word)
    return sorted(risk)


ROLE_ONLY = {
    "plan-only": ("plan", "planner"),
    "review-only": ("review", "reviewer"),
    "research-only": ("research", "researcher"),
    "verify-only": ("verification", "verifier"),
    "verification-only": ("verification", "verifier"),
}


def evaluate(facts):
    task_type = facts.get("task_type")
    scope = facts.get("scope")
    if scope is not None and scope not in SCOPES:
        raise ValueError(f"unknown scope: {scope}. Valid scope values are {', '.join(SCOPES)}")
    risk = normalize_risk(facts.get("risk", ()))
    critical = risk
    if critical:
        lane, reason = "critical", "Elevated risk: " + ", ".join(critical)
    elif scope in COORDINATED_SCOPES or facts.get("architectural_impact"):
        lane, reason = "complex", "Scope requires coordination or architectural decisions"
    elif task_type == "question" and scope == "narrow" and not risk:
        lane, reason = "instant", "Narrow read-only question"
    elif task_type in {"text", "style", "config", "typo"} and scope == "local" and not risk and facts.get("difficulty") in {"low", "simple"}:
        lane, reason = "fast", "Local low-risk edit"
    else:
        lane, reason = "standard", "Bounded work requires independent review"
    decision = {
        "lane": lane,
        "initial_lane": lane,
        "reasons": [reason],
        "escalations": [],
        "facts": {**facts, "risk": risk},
    }
    return dict(decision, required_evidence=required_checks(decision))


def escalate(policy, facts):
    merged = dict(policy["facts"], **facts)
    merged["risk"] = sorted(set(policy["facts"].get("risk", ())) | set(facts.get("risk", ())))
    updated = evaluate(merged)
    old_lane, new_lane = policy["lane"], updated["lane"]
    escalations = list(policy["escalations"])
    if LANES.index(new_lane) > LANES.index(old_lane):
        escalations.append({
            "from": old_lane,
            "to": new_lane,
            "reason": updated["reasons"][0],
            "at": datetime.now(timezone.utc).isoformat(),
        })
    else:
        updated["lane"] = old_lane
        updated["reasons"] = list(policy["reasons"])
    updated.update(initial_lane=policy["initial_lane"], escalations=escalations)
    return dict(updated, required_evidence=required_checks(updated))


def required_checks(policy):
    facts = policy["facts"]
    deliverable = ROLE_ONLY.get(facts.get("deliverable"))
    if deliverable:
        evidence_id, role = deliverable
        return [{"id": evidence_id, "role": role, "independent": False}]
    level = LANES.index(policy["lane"])
    if not level:
        return []
    checks = [
        ("packet" if level == 1 else "mini_spec" if level == 2 else "spec", "lead"),
        ("diff_inspected", "worker"),
        ("focused_checks", "worker"),
        ("acceptance_coverage", "worker"),
        ("acceptance", "lead"),
    ]
    if facts.get("task_type") == "bug":
        checks.extend((name, "investigator") for name in (
            "reproduction", "root_cause", "alternatives_ruled_out", "regression_check",
        ))
    if level >= 3:
        checks.extend((("dependency_plan", "planner"), ("integration_checks", "worker")))
    if level >= 4:
        checks.extend((("investigation", "investigator"), ("architecture", "arch"), ("rollback", "lead")))
    checks.extend((check, "worker") for check in facts.get("checks", ()))
    result = [{"id": name, "role": role, "independent": False} for name, role in checks]
    if level >= 2:
        result.append({"id": "review", "role": "reviewer", "independent": True})
    if level >= 3 or facts.get("runtime") or facts.get("ui"):
        result.append({"id": "verification", "role": "verifier", "independent": level >= 2})
    return result


def lead_can_record(check):
    return (
        not check["independent"]
        and check["id"] not in {"review", "verification"}
        and check["role"] in {"lead", "investigator", "arch", "planner"}
    )


def can_finish(policy, task, revision):
    required = required_checks(policy)
    if required and not revision:
        return False
    implementers = set(task.get("implementation_actors", ()))
    evidence = {
        (item.get("id"), item.get("role")): item
        for item in task.get("evidence", ())
    }
    independent_actors = set()
    for check in required:
        item = evidence.get((check["id"], check["role"]), {})
        if item and item.get("passed") is not True:
            return False
        if not item or item.get("revision") != revision:
            lead = evidence.get((check["id"], "lead"), {})
            if not lead_can_record(check) or lead.get("passed") is not True or lead.get("revision") != revision:
                return False
        if check["independent"]:
            actor = item.get("actor")
            if (not implementers or not actor or item.get("independent") is not True
                    or actor in implementers or actor in independent_actors):
                return False
            independent_actors.add(actor)
    return True
