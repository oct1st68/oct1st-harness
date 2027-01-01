# Harness module contracts

New modules live in `live/harness/`. Signatures below use Python types: `Record` is a JSON-compatible dict, paths are `pathlib.Path`, IDs and revisions are strings. Pass state paths and provider operations explicitly. The CLI maps execution failures to 1, invalid input to 2, blocked prerequisites to 3 and conflicts to 4. Read-only calls leave durable state untouched.

| Module | Interface |
| --- | --- |
| `policy.py` | `evaluate(facts: Record) -> Record` returns lane, reasons and required evidence from task type, difficulty, risk, scope, requested deliverable and checks. `escalate(policy: Record, facts: Record) -> Record` can only raise the lane. `required_checks(policy: Record) -> list[Record]` names checks and independent roles. `can_finish(policy: Record, task: Record, revision: str) -> bool` requires current evidence. |
| `task_state.py` | `create(state: Path, request: Record) -> Record`, `load(state: Path, task_id: str) -> Record`, `mutate(state: Path, task_id: str, expected_version: int, operation_id: str, event: Record) -> Record`. `finish(state: Path, task_id: str, expected_version: int, operation_id: str, revision: str, *, ledger: Path, authorize: Callable) -> Record`. The callback is `authorize(action: str, task: dict, target: str) -> bool`. It applies only to destructive operations, defaults to denial when absent and receives CLI authorization only with explicit `--yes`. `ledger_lock(state_dir: Path)` takes an exclusive flock on `state_dir/ledger.lock`, beside the ledger. Package I uses it for legacy appends. `classify_failure(evidence: Record) -> str`, `retry_decision(task: Record, step_id: str, cause: str) -> Record`, `reconcile(task: Record, observations: Record) -> Record`, `resume(state: Path, task_id: str, expected_version: int, operation_id: str, observations: Record) -> Record`. |
| `worktree.py` | `inspect(project: Path) -> Record`, `fingerprint(project: Path, paths: Sequence[Path] = ()) -> str`, `create(state: Path, project: Path, task_id: str, base: str) -> Record`, `status(state: Path, task_id: str) -> Record`, `cleanup(state: Path, task_id: str, *, authorized: bool = False) -> Record`. An empty path sequence fingerprints the whole tree. |
| `dispatch.py` | `validate_plan(plan: Record, worktree: Path) -> Record`, `dispatch(state: Path, task_id: str, adapter: Adapter, *, parallel: bool = False, limit: int = 2) -> Record`, `collect(state: Path, task_id: str, step_id: str, adapter: Adapter) -> Record`. Adapter methods are `launch(job: Record) -> Record`, `inspect(terminal: Record) -> Record`, `followup(terminal: Record, job: Record) -> Record`. A job carries task/step/attempt IDs, provider/model, cwd, revision, packet and report paths. A terminal record carries backend, identity and delivery status. Inspection returns running, complete, failed or unknown plus available report identity. |
| `routing.py`, `stats.py` | `select(request: Record, candidates: Sequence[Record], history: Iterable[Record], *, use_history: bool = True) -> Record` returns the eligible provider/model and selection evidence. `aggregate(rows: Iterable[Record], *, group_by: str | None = None) -> Record` reports known denominators and nullable metrics. `suggest(rows: Iterable[Record]) -> list[Record]` preserves the cohort threshold in the spec. |

## Task records and events

`STATE/tasks/flow-<uuid>/task.json` uses schema 1 and a monotonic integer version. Top-level fields are `schema, task_id, version, workspace, request, acceptance, task_type, difficulty, risk, initial_lane, lane, escalations, phase, owner, steps, decisions, blockers, artifacts, failures, retry_count, fallback_count, handoff_count, created_at, updated_at, finished_at, finish, reopened`. Workspace contains `id, session, project, git_common_dir, worktree, branch, base, revision`. Acceptance entries are `{id, check}`. Step records key by step ID and carry role, owner, scope, owned paths, allowed interfaces, dependencies, requirement IDs, checks, state, attempt ID, provider, model, terminal identity, revision, report path/hash, timestamps and evidence. Artifact paths are relative to the task directory. Unmeasured metrics and unfinished timestamps use JSON null.

Mutation events have `{type, payload}`. The operation ID and expected version are separate arguments. Supported names are `plan_set` (steps), `phase_changed` (phase, reason), `lane_escalated` (lane, risk, reason), `decision_recorded`, `blocker_recorded`, `artifact_registered`, `step_reserved`, `step_launched`, `report_collected`, `check_recorded`, `failure_recorded`, `retry_scheduled`, `fallback_selected`, `handoff_recorded`, `reconciled`, `cancelled` and `reopened`. Step events carry step and attempt IDs. Result evidence also carries revision and report hash where applicable. Finish owns the internal `finish_pending` and `finished` transitions. Terminal phases accept only explicit reopen as a linked attempt. See the spec's durable task state section for phase edges, locking and ledger recovery.

Use disposable fixture directories for fake HOME, task state, Git repositories and fake provider executables. Use JSON hook fixtures for each backend and bind reports to task/step/attempt/revision. Worktree paths and terminal identifiers must be deterministic fixtures or supplied by the fake backend.

## File ownership

| Package | Files |
| --- | --- |
| A | `policy.py`, `lead.py`, `enforce.py`, `gate.py`, `test_policy.py`, `test_lead_budget.py`, `test_flow_docs.py`, `live/skills/flow/`, `live/agents/*.md`, `live/AGENTS.md` |
| B | `task_state.py`, `test_task_state.py`, `test_recovery.py` |
| C | `worktree.py`, `dispatch.py`, `herdr_role.py`, `test_worktree.py`, `test_dispatch.py` |
| D | `routing.py`, `stats.py`, `tracker.py`, `dash.py`, `dashboard.html`, `test_routing.py`, `test_stats.py`, `test_metrics_dashboard.py` |
| I | `harness.py`, `test_harness.py`, `test_herdr_role.py`, `test_cli.py`, `test_integration.py`, root runner and release scripts, baseline and integration documentation |

Unqualified Python and HTML paths are relative to `live/harness/`. Only I edits `harness.py` and either existing test module. I owns contract changes and integrates T6, T9, T12 and T15 in order.

## Herdr prompt provenance

Claude Code supplies no trusted origin field. For the Lead prompt hook, trim leading whitespace, remove one optional opening `pasted_content` tag, then trim whitespace again. Prefixes `<hc from=`, `<task-notification`, `[SYSTEM NOTIFICATION` and `<system-reminder` identify injected input. Other prompts are treated as user input, including genuine pastes. This heuristic can misclassify a user paste that starts with a reserved marker, or a future injected format that lacks one. The legacy backend injects no prompts. When Claude supplies a prompt ID, the session deduplicates it before resetting either budget. Calls without an ID cannot be deduplicated. Direct `hc send` is denied for the Lead, including sends to its own terminal. The role launcher provides follow-up delivery to child terminals.

The CLI binds a created worktree with the integration event `worktree_bound` (worktree path and fingerprint). The dispatch adapter's optional `select(task, step)` returns the routing decision before reservation. The reservation keeps the selected provider, model and fallback evidence alongside the step.


Task updates accept planning and progress events. Reservations, launch outcomes, reports, check evidence, failures and reconciliation are internal. Manual evidence import uses a role-launch receipt binding the archived report's path, role, actor and hash. Import checks the actor and role against the launcher record for the archive directory. It checks the task ID, revision and allowed check IDs against current task state. Receipts catch mistakes. A lead with a general shell can forge local records, so receipts cannot prove independence.
