## Goal

Upgrade Claude Code's existing workflow so the user can continue giving natural-language requests in Herdr while the Lead delegates according to risk, runs independent work concurrently, resumes interrupted tasks and accepts results against recorded evidence.

Keep `flow` as the main Claude Code entry point. Extend the existing Python harness using only the standard library. No new manager, framework, provider, credential changes, automatic merge, push or deployment. Develop and test in `~/Projects/flow-v2`. Installation is a separate, reversible operation.

## Context

- `docs/request.md` defines the five lanes, recovery requirements, implementation phases and 30 mandatory scenarios.
- `live/` is the staging copy. Installation maps `harness/`, `skills/flow/` and `agents/` into `~/.claude/`, and `AGENTS.md` into `~/.agents/AGENTS.md`. Inspect actual links and targets before installation.
- `live/AGENTS.md:3-9` governs entry, delegation, web research and user preferences. It restricts agy delegation more narrowly than the current reviewer and verifier policy. Explicitly reconcile the permitted roles for this upgrade.
- `live/skills/flow/SKILL.md:22-73,77-99,131-137,167-203` contains overlapping routing, planning, review, failure, ledger and improvement instructions. The main file is 203 lines. `live/agents/planner.md:10` mandates planning for every multi-step task.
- `live/skills/flow/references/herdr.md:15-25,90-109,137-147` prohibits direct project reading, requires Planner and describes two distinct terminal lifecycles. `external-models.md:66-71` mandates review of every worker diff.
- `live/harness/harness.py:16-31,344-400,616-643,736-775,813-901` owns state paths, hook dispatch, provider selection, ledger and CLI. `reference/settings-excerpt.json:1-122` already connects prompt, pretool, session, agent and stop hooks. Preserve unrelated settings.
- `live/harness/lead.py:32-61,208-240` exempts broad roots, accepts saved shell output and returns no denial on exceptions. `test_harness.py:688-761` explicitly permits several source-to-`/tmp` copies. These are incompatible with enforced bounded reading.
- `live/harness/herdr_role.py:63-93,394-460,560-588,618-773` supplies provider adapters, relay, follow-ups and launch. App launch returns before completion and reuses a temporary report path. Legacy Herdr blocks and closes successful panes. The three-pane display limit is separate from execution concurrency.
- `live/harness/tracker.py:12-13,122-142` provides short-lived runs and a 30-minute failure cooldown. `dash.py:49-56`, `dashboard.html:217-235` expose runs and ledger data. `statusline.py:109-158` handles quota display.
- Recomputed `reference/ledger-sample.jsonl` baseline: 50 rows, 38 with positive `fail_rounds`, 59 failed rounds, 101 findings. Numeric fields are strings. Historical rows lack measured token, lane and cause data.
- `reference/workflow.py:28-102`, `budget.py:1-28`, `batch.py:1-28` provide useful argparse, lock, atomic replacement and executor patterns. Replace unconditional HEAD worktrees, incomplete task transitions, per-file budget locking across replacement, and launch-only success handling. Never run `reference/install.py` or `reference/test.sh`.
- Reported baseline is 87 passing unittest tests. `live/harness/test_harness.py:14-21` sets temporary harness paths but some tests still use `Path.home()`. Isolate HOME before imports and child processes.

## Design

### Boundaries

| Owner | Responsibility |
|---|---|
| Claude Lead | Interpret intent, risk, acceptance, technical trade-offs, exceptions and final acceptance |
| `flow` | Select the lane and required expertise, describe escalation and explicit stop conditions |
| `policy.py` | Compute minimum lane, required evidence, legal escalation and completion predicates from structured facts |
| `lead.py`, `enforce.py`, `gate.py` | Enforce prompt provenance, access limits, flow entry, delegation and existing permission rules |
| `task_state.py` | Own task records, transitions, evidence, retry budgets, recovery and ledger commit |
| `dispatch.py` | Validate plans, reserve ownership, schedule eligible work and collect reports |
| `herdr_role.py` | Launch, inspect, follow up and relay through existing backends |
| `worktree.py` | Inspect Git state, fingerprint revisions and manage harness-created worktrees |
| `routing.py`, `stats.py` | Select eligible providers and aggregate measured outcomes |
| `harness.py` | Retain current CLI and hook entry points, delegate new subcommands to modules |

All new modules live in `live/harness/`. Pass harness paths and existing provider functions into modules explicitly. Keep imports acyclic. Use `argparse`, `pathlib`, `fcntl`, `subprocess`, `concurrent.futures`, `hashlib`, `statistics` and existing helpers. Never invoke a shell with interpolated user input.

### Lane policy

Apply risk before size. The Lead supplies task type, difficulty, risk flags, scope, requested deliverable and required product checks. Harness returns required steps and reasons. Explicit plan-only, review-only, research-only and verification requests retain their role and stop condition.

| Lane | Entry and required evidence |
|---|---|
| Instant | Narrow read-only question. Lead answers directly within budget. No mandatory terminal, spec, task directory or ledger row. Delegate broader investigation when necessary. |
| Fast | Local, low-risk text, style or simple configuration. Lead packet with scope and checks, worker self-check, Lead acceptance. Independent review may be omitted only with complete evidence and no elevated risk. UI behavior still needs appropriate product evidence. |
| Standard | Bounded logic, bug or local refactor. Lead mini-spec with requirement IDs and checks, worker self-check, independent Reviewer. Verifier required for runtime-dependent claims. |
| Complex | Multiple modules, interfaces, significant dependencies or multiple workers. Full Planner spec, dependency graph, ownership, integration checks, independent Reviewer and Verifier on the same stable revision. Scout, Researcher and Arch as needed. |
| Critical | Authentication, authorization, security, migrations, data loss, money, concurrency, permissions or difficult rollback. Investigation, architecture assessment, full spec, explicit rollback plan, independent review, integration and regression checks, independent verification and Lead acceptance. |

- Every bug requires reproduction, root cause at `path:line`, ruled-out alternatives and a regression check before implementation.
- Escalate Fast on expanded scope, Standard on architectural impact, any lane on critical risk. Unexpected interfaces pause affected work for assessment. Spec contradictions return to their author. Serious findings require stronger checks.
- Persist initial lane, current lane, risk flags and timestamped reasons. Active lanes cannot decrease. Omit an unstarted optional step only when its need has been disproved and acceptance remains covered.
- Workers inspect their diff, preserve user changes, check scope and acceptance, run focused tests and applicable lint/type/build checks, fix discovered defects and report evidence per requirement. Self-check never satisfies required independent roles.
- Preserve outside-Herdr behavior, explicit user approvals, specialist skills, project skill scan, writing preferences and review boundaries. Scope five-lane exceptions explicitly to Herdr.

### Lead access and hooks

- Use the existing `herdr_main(event)` identity boundary. Apply the new policy only to the main Claude session in either Herdr backend. Preserve attachment handling, subagent and external worker behavior.
- Centralize prompt classification in `enforce.py`. Reset the read counter and existing per-request edit counter only on a genuine user prompt. Reject agent-originated events, `<hc ...>`, system notifications, relay envelopes, task notifications, resume prompts and other known injected sources. Never reset on session start, compact, stop or tool events.
- Capture actual prompt-hook fixtures for both backends. Use trusted event metadata where available. Ambiguous origins retain the current budget. Do not infer user identity solely from the absence of an `<hc>` prefix.
- Store `{request_id, files, lines}` under a validated session/workspace key in `STATE`. Lock a stable sibling lockfile for reset and read-modify-write. Atomically replace data. Reject missing or corrupt budget state for project reads.
- Permit `Read` of a known regular project source or documentation file with an explicit positive integer `limit`. Reserve the requested limit before access. Count canonical distinct paths and cumulative lines, including repeat reads, at most three files and 300 lines. Reject invalid offsets, unsupported targets and traversal.
- Resolve paths against the trusted project root and check both lexical and resolved paths. Deny credentials, `.env` variants, authentication stores, private keys, secret directories and sensitive configuration before exemptions. Reject aliases through symlinks, device paths and `/proc`. Keep user-provided visual attachment rules.
- Exempt workflow documentation, authorized task state, reports, packets and `/tmp` from source accounting. A project rooted under `/tmp` still counts as a project. Exemptions never authorize project edits, counter manipulation or reading secrets.
- Deny project `Grep`, `Glob`, notebook edits and arbitrary source-reading shell or interpreter commands, including wrappers, substitutions, pipelines, redirects and copying source into exempt locations. Permit narrowly validated management commands, metadata summaries, report access and existing safe dispatch operations. Reject unresolved shell forms. Use bounded `Read` or worker-provided evidence for relevant diff excerpts.
- Tighten broad write exemptions so the Lead cannot modify project files, gates, task-owned state, installed executable workflow code or budget files through an alternate tool. Keep packet creation available in designated locations.
- Return an actionable denial on access-policy exceptions. Keep existing destructive-action, search, comment, headless-agent, trust and permission checks. Extend the Herdr-reference check to new dispatch commands. A hook cannot certify semantic acceptance.

### Durable task state

Use `STATE/tasks/flow-<uuid>/task.json` with private directories and files, stable lockfiles, validated identifiers and relative artifact paths. Keep sanitized `request.md`, `acceptance.md`, optional `spec.md`, `decisions.md`, `research/`, `workers/`, `checks/`, `metrics.json` and `result.md` as needed.

```json
{
  "schema": 1, "task_id": "flow-<uuid>", "version": 1,
  "workspace": {"id": "...", "session": "...", "project": "...", "git_common_dir": "...", "worktree": "...", "branch": "...", "base": "...", "revision": "..."},
  "request": "request.md", "acceptance": [{"id": "R1", "check": "..."}],
  "task_type": "bug", "difficulty": "medium", "risk": [],
  "initial_lane": "standard", "lane": "standard", "escalations": [],
  "phase": "created", "owner": "lead", "steps": {},
  "decisions": [], "blockers": [], "artifacts": {},
  "failures": [], "retry_count": 0, "fallback_count": 0, "handoff_count": 0,
  "created_at": "...", "updated_at": "...", "finished_at": null,
  "finish": null, "reopened": false
}
```

- Each `steps[id]` contains role, owner, scope, canonical owned paths, allowed interfaces, dependencies, requirement IDs, checks, state, attempt ID, provider, model, terminal identity, revision, report path/hash, timestamps and evidence. Derive pending, completed and failed lists from step states.
- Main path: `created → investigating/planning → ready → implementing → checking → completed`. Skip optional stages according to policy. `checking` contains independent reviewing, verifying and test steps. Failures enter `fixing`, then implementation or checking. Any active phase may enter `blocked`, `failed` or `cancelled`. Resume requires reconciliation. Terminal states reject mutations except explicit reopen creating a linked new attempt.
- Persist each mutation under `flock` with a version check and operation ID. Write a unique sibling temporary file, flush, fsync, replace and fsync the directory. Reject invalid transitions, arbitrary field overwrites, stale updates and unknown schema versions.
- Harness alone writes aggregate state. Agents write individual reports. Archive each completed turn before reuse. Bind reports to task, step, attempt, revision and scope. Pass concise status, changed files, tests, risks and report path to the Lead. Reuse unchanged evidence by hash.
- Finish validates required evidence and current revision, persists a pending immutable ledger entry, then under a shared ledger lock checks task ID, appends once, fsyncs and finalizes state. Recover interrupted finishes by matching the recorded entry. Serialize legacy additions with the same lock. Reject conflicting duplicate finishes.
- Preserve existing ledger and legacy session data in place. Keep active and blocked checkpoints across reboot. Offer explicit dry-run cleanup of completed task artifacts older than 30 days, retaining ledger, final summary and installation backups. Clean temporary relay files only after archival.

### Execution and recovery

- Validate the entire dependency graph before launch. Reject cycles, missing dependencies, duplicate IDs, escaping paths and undeclared worker ownership. Detect exact, directory-prefix and symlink-equivalent conflicts across active tasks in the same worktree.
- Reserve eligible steps and paths under a shared workspace lock before launching. Acquire locks consistently in workspace, task, ledger order. Never hold locks during terminal calls. Release ownership only after confirmed completion or reconciliation.
- Default to two concurrent jobs per workspace, configurable with a positive bounded limit. Count live app terminals until completion. Use a bounded executor for independent discovery, workers, focused checks and review/verification. Serialize overlapping work or assign integration ownership.
- Generate unique terminal names from workspace, task and step IDs. Reuse a healthy matching context for related fixes. Preserve app `send`, asynchronous relay and legacy blocking launches. Do not interpret app exit zero as task completion.
- Fingerprint HEAD, staged and unstaged changes, relevant untracked contents, renames and deletions. Freeze writers before integration review. Compare fingerprints at launch, report collection and finish. Invalidate affected evidence after changes, conservatively invalidate all when scope is uncertain.
- On timeout or disconnect inspect recorded terminal, running process, report, current diff and ownership before retrying. An uncertain delivery remains blocked. Never duplicate a live worker or overwrite unreported edits.
- Classify failures as quota, rate limit, timeout, provider unavailable, terminal disconnected, environment, dependency, implementation, specification, architecture, review, verification, missing information, permission or unknown.
- Send implementation findings to the original worker with evidence. Route specification failures to the author, architecture failures to Arch and missing facts to Scout or Researcher. Diagnose environment and dependency failures separately.
- Preserve the existing three-failed-round limit per line of work. Test the first failed assumption, reassess root cause, scope and model after the second, then stop that line after the third. Bound operational retries to two per step with backoff and at most one attempt per eligible fallback per cycle. Persist budgets across sessions. Permission failures receive no automatic retry.
- Resume verifies project and worktree identity, diff, terminal state, report hashes and acceptance evidence. Continue at the last proven boundary. Preserve partial work, unowned edits and unrelated runnable steps.
- Worktree creation requires a Git repository, valid task mapping and verified base. Inspect staged, unstaged and untracked changes. Block creation from HEAD when required changes are uncommitted or dependency is uncertain. Use a separate task branch and path, record ownership and never auto-merge. Cleanup requires explicit authorization, a harness-owned mapping and a clean, inactive tree.

### Routing and measurement

- Keep existing provider capability checks, Codex account selection, quota thresholds, cooldown and fallback restrictions. Select by role, task type, difficulty, risk, context and availability; difficulty picks among the worker fallbacks but does not move work off a healthy Pi. Use the configured model selection mechanism and verify actual launch arguments.
- Default to Copilot for Scout, with `--allow-all` and no fallback engine, agy then search-capable Codex for Researcher, reasoning-capable Codex then Claude for Arch and Planner, Pi for every worker lane, eligible agy or independent Claude for Reviewer and Verifier. Codex, agy and Claude take a worker only after three consecutive Pi failures within 30 minutes or when Pi is not installed; a Pi success resets that count. Preserve researcher restrictions and isolated research directories.
- Reuse the existing account picker under a shared account lock. Namespace task-local failures and terminal records by workspace. Keep provider-wide quota data shared without racing updates.
- Compare historical results only within matching role, task type, difficulty and risk cohorts. Require at least 20 measured outcomes per candidate before changing default order. Prefer higher first-pass and lower implementation failure rates, then fewer fix rounds and lower measured completion time or cost. Record cohort size, reason and policy version. Default on insufficient evidence. Provide `--no-history` rollback.
- History may reorder eligible candidates only. It cannot change permissions, risk classification, required checks or reviewer independence.
- Extend ledger rows with all fields in request §15, retaining legacy names. Store measured role/model/provider assignments, timestamps, wall seconds, verification level, failure causes, escalation reasons and counters. Missing tokens, cost or unsupported metrics remain JSON `null`.
- First-pass means the first submitted implementation met all required checks without a corrective implementation round. Infrastructure retries alone do not count as code failures. Unknown legacy first-pass stays unknown. Count one failed round per rejected submission, separately from finding count. Report reopened work separately.
- Aggregate lane/model counts, known-denominator first-pass, mean and median wall time, fix rounds, causes, fallback, measured tokens, verification, reopen rates, active/blocked work and available quota. Suggestions require sufficient samples and report associations without claiming causation.

### CLI and installation

- Add `harness task create|list|show|update|resume|finish|cancel|reopen|cleanup`, `dispatch ID [--parallel] [--limit N]`, `worktree create|list|status|cleanup`, `stats [--last N] [--by-model|--by-lane]`, `failures --group-by cause`, `optimize --suggest` and `doctor`.
- Create accepts lane, project, request and acceptance paths. Updates accept validated events or a structured plan file. Support `--json`, help and examples. Return 0 for success, 1 for execution failure, 2 for invalid input, 3 for blocked prerequisites and 4 for conflict or stale state. Preserve legacy exit contracts.
- Add repository-root `install.py`, `rollback.py` and a recorded baseline manifest. Both scripts accept `--home`. Use an explicit file allowlist, including only changed workflow files. Preserve unrelated configuration and the existing hooks unless a verified change is necessary.
- Preflight logical paths, resolved targets, symlink topology, existing hashes, modes and expected absence of new files. Reject drift, unexpected links and unsafe destinations before writing. Preserve legitimate links by replacing their verified targets.
- Acquire an installation lock, create a timestamped private backup and manifest containing before/after hashes, modes, missing-file markers and target mappings. Stage replacements alongside targets. Install dependencies before entry points, quiesce affected dispatch and run post-install smoke checks with isolated state.
- Journal each replacement. Automatically restore on failure, recover interrupted transactions before another install and retain backups. Rollback preflights every installed hash and link before restoring anything. Refuse changed files unless `--force` is explicit. Remove only unchanged files created by that installation.
- Never run the reference installer. Test installation against fake HOME. Actual activation belongs to the authorized integration run, outside this read-only planning task.

## Requirements

Each numbered scenario below becomes an automated `unittest` method `test_sNN_*`. Run through the production CLI or hook entry point wherever applicable.

| ID | Observable check and expected result |
|---|---|
| R1 | S01. A narrow question selects Instant with zero role launches, mandatory checkpoints or ledger writes. |
| R2 | S02. Three known source files totaling 300 requested lines pass. Workflow docs, reports and state consume zero lines. |
| R3 | S03. The Read tool denies a fourth project file, line 301, invalid limits and concurrent over-reservations. Shell behavior retains the baseline limits documented in verification.md. |
| R4 | S04. A genuine subsequent user prompt resets the previous request's budget exactly once. |
| R5 | S05. `<hc>`, injected notifications, session events and compact preserve spent budget. |
| R6 | S06. Lead project edits fail through native tools and Bash, including aliases. Worker and subagent access remains unchanged. |
| R7 | S07. Fast accepts a scoped packet and complete self-check without Planner or mandatory independent review. |
| R8 | S08. Standard cannot finish without independent review, bug evidence and applicable runtime checks. |
| R9 | S09. Fast expands across modules or discovers permission impact, escalates with reason and requires newly applicable checks. |
| R10 | S10. Critical refuses downgrade, absent rollback evidence, self-review and quota-driven verification omissions. |
| R11 | S11. Missing diff inspection, failed focused checks or uncovered requirements prevent worker acceptance. |
| R12 | S12. Two disjoint workers actually overlap execution, bounded by configured concurrency. Test independent discovery and focused checks too. |
| R13 | S13. Exact, parent-directory and resolved-path ownership conflicts serialize or reject without a second writer. |
| R14 | S14. Pending dependencies prevent launch. Cycles and unknown dependencies fail before side effects. |
| R15 | S15. Reviewer and Verifier receive identical integrated fingerprints and independent role identities. |
| R16 | S16. Staged, unstaged or untracked changes invalidate relevant reports and prevent stale completion. |
| R17 | S17. Exhausted quota selects the next eligible provider, records fallback and preserves capability restrictions. |
| R18 | S18. A timed-out live worker is inspected and retained. Uncertain delivery cannot create a duplicate. |
| R19 | S19. Two failures with the same cause require reassessment and a changed approach or eligible model. |
| R20 | S20. Third failed round stops that line. Operational budgets survive resume. Permission denial has zero automatic retries. |
| R21 | S21. Restart with a partial diff, expired terminal and archived evidence resumes from the last valid step without overwriting work. |
| R22 | S22. Concurrent finish, repeated finish and crash after ledger append produce exactly one matching row. |
| R23 | S23. The legacy sample reads as 50 tasks, 38 positive failure counts, 59 rounds and 101 findings without rewriting it. |
| R24 | S24. Unknown tokens stay null, absent values leave denominators, and subthreshold history cannot change routing. |
| R25 | S25. Concurrent sessions in different workspaces retain distinct task, terminal, budget and ownership state with safe shared quota updates. |
| R26 | S26. Temporary Git repository tests preserve dirty changes, reject unsafe bases and refuse cleanup of modified or foreign worktrees. |
| R27 | S27. Existing CLI commands, provider wrappers, ledger, dashboard, statusline and both role backends retain their supported interfaces. |
| R28 | S28. Outside Herdr, existing flow entry, edit limits, delegation and external-model paths continue to work. |
| R29 | S29. Existing permission gates, sensitive-file denial, trust handling and failure-closed access checks pass adversarial fixtures. |
| R30 | S30. Fake-HOME install and rollback restore original bytes, modes and symlinks. Drift, interrupted replacement, failed smoke and post-install edits exercise refusal and recovery. |

- R31. `harness doctor --json`, CLI help and invalid-input tests prove actionable diagnostics, stable output and safe path/argument handling.
- R32. Statistics and dashboard fixtures prove grouping, medians, cause separation, known denominators, sufficient-sample routing, suggestions and history rollback.
- R33. Static policy checks confirm `SKILL.md` is shorter than 203 lines, obsolete unconditional rules are removed and all affected instructions agree. Read the resulting workflow against every lane.
- R34. Run the isolated full suite and an actual Herdr journey when available. Start Claude in a disposable project, ask a question, delegate a small edit, dispatch independent work, interrupt and resume, review and verify the integrated revision, then inspect the ledger. Record observed behavior separately from mocked backend tests.
- R35. Installation evidence includes baseline, backup manifest, successful smoke, rollback exercise, active-version check and a Vietnamese final report covering request §25. Never claim unmeasured gains or real integration from mocks.

## Tasks

Use four implementation packages A–D and one integration package I. Paths below are relative to `live/harness/` unless prefixed with `live/`, `docs/` or repository root. Each package owns its named files exclusively. I owns shared CLI wiring, existing test adaptations and release scripts.

Run validation from `live/harness/` through `python3 ../../run_tests.py MODULE...`. T1 creates this stdlib runner. It sets fresh HOME, `.cache`, `HARNESS_HOME`, account directories, XDG paths and controlled provider environment before importing tests or spawning children. All stateful tests use disposable directories.

### Phase 0 — Audit and baseline

- T1 (I, R23, R27–R30, R35). Create root `run_tests.py`, `baseline.json`, `docs/audit.md`. Inspect installed targets read-only, staging differences, symlinks, uncommitted changes, hook settings, role definitions, provider capabilities and reference code. Record hashes and a private baseline backup before edits. Load `benchmark-optimization-loop`. Validate `python3 ../../run_tests.py test_harness test_herdr_role` and recompute ledger totals. Depends on none.
- T2 (I, R1–R35). Record the module contracts, event names, fixture layout and ownership in `docs/contracts.md`. Freeze function signatures for policy evaluation, task mutation, dispatch adapters, fingerprints and routing. Load `dispatching-parallel-agents`. Validate `python3 ../../run_tests.py test_harness`. Depends on T1.

### Phase 1 — Routing and overhead

- T3 (A, R1, R7–R11, R29). Add `policy.py` functions `evaluate`, `escalate`, `required_checks`, `can_finish` and `test_policy.py`. Implement lane predicates, bug prerequisites, self-check and independent evidence requirements. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_policy`. Depends on T2.
- T4 (A, R2–R6, R28–R29). Update `lead.py`, `enforce.py`, `gate.py`; add `test_lead_budget.py`. Implement prompt classification, synchronized budget, path checks, safe Bash handling and hook guidance. Load `systematic-debugging`, `tdd-workflow`. Validate `python3 ../../run_tests.py test_lead_budget`. Depends on T2.
- T5 (A, R1–R11, R28–R29, R33). Rewrite `live/skills/flow/SKILL.md`, both references, affected `live/agents/*.md` and the relevant clauses in `live/AGENTS.md`. Add `test_flow_docs.py`. Preserve the improvement workflow and licensing. Load `verification-loop`. Validate `python3 ../../run_tests.py test_flow_docs test_policy`. Depends on T3–T4.
- T6 (I, R2–R6, R27–R29). Wire `harness.py:hook`, `check_tool` and guidance to A. Update conflicting `test_harness.py` expectations for prohibited bypasses while retaining safe management cases. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_harness test_lead_budget test_policy`. Depends on T3–T4.

### Phase 2 — Execution infrastructure

- T7 (B, R7–R11, R19–R25, R31). Add `task_state.py`, `test_task_state.py`. Implement create, load, locked mutation, transition validation, artifacts, finish journal, reopen and retention. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_task_state`. Depends on T2 contracts. Can develop in parallel with A using policy fixtures.
- T8 (B, R16, R18–R22, R25). Add `classify_failure`, `retry_decision`, `reconcile`, `resume` and `test_recovery.py`. Test crash windows, stale evidence, unreported work and bounded retry. Load `systematic-debugging`, `tdd-workflow`. Validate `python3 ../../run_tests.py test_recovery test_task_state`. Depends on T7.
- T9 (I, R7–R11, R19–R25, R27, R31). Wire `harness.py:main`, `ledger`, `ledger_rows` to B and A. Add `test_cli.py`. Preserve legacy rows, use shared ledger locking and test CLI round trips. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_cli test_task_state test_recovery test_harness`. Depends on T6–T8.

### Phase 3 — Parallel execution

- T10 (C, R15–R16, R25–R26). Add `worktree.py`, `test_worktree.py`. Implement `inspect`, `fingerprint`, `create`, `status`, `cleanup` against temporary Git repositories. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_worktree`. Depends on T2 contracts. Can develop alongside A and B.
- T11 (C, R12–R18, R21, R25, R27). Add `dispatch.py`, `test_dispatch.py`. Implement graph validation, reservations, execution slots, stable checks, collection and reconciliation. Update `herdr_role.py` launch, relay and follow-up adapters to preserve turn-specific reports and terminal identities. Load `dispatching-parallel-agents`, `tdd-workflow`. Validate `python3 ../../run_tests.py test_dispatch test_worktree test_herdr_role`. Depends on T7–T8 and T10.
- T12 (I, R12–R18, R21, R25–R27, R31). Connect dispatch and worktree CLI routes in `harness.py`. Extend `test_herdr_role.py` and `test_cli.py` for both backend lifecycles and concurrent subprocesses. Load `verification-loop`. Validate `python3 ../../run_tests.py test_dispatch test_herdr_role test_cli test_recovery`. Depends on T9 and T11.

### Phase 4 — Model routing and metrics

- T13 (D, R17, R19, R23–R25, R32). Add `routing.py`, `stats.py`, `test_routing.py`, `test_stats.py`. Implement capability filtering, history thresholds, measured aggregates, defaults, explanations and suggestions. Update `tracker.py` for scoped failures and shared quota synchronization. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_routing test_stats`. Depends on T2 contracts. Can develop alongside A–C with isolated fixtures.
- T14 (D, R23–R25, R27, R32). Extend `dash.py:snapshot`, `dashboard.html` and `test_metrics_dashboard.py`. Display measured task outcomes, running and blocked tasks, quota and missing values safely. Preserve statusline compatibility. Load `verification-loop`. Validate `python3 ../../run_tests.py test_metrics_dashboard test_stats`. Depends on T13.
- T15 (I, R17, R23–R25, R27, R31–R32). Connect `harness.py` provider selection, stats, failures, optimize and doctor commands. Ensure C's adapter uses the same selector and keeps legacy overrides. Load `tdd-workflow`. Validate `python3 ../../run_tests.py test_routing test_stats test_cli test_harness test_herdr_role`. Depends on T12–T14.

### Phase 5 — Integration and hardening

- T16 (I, R27–R31, R35). Add root `install.py`, `rollback.py` and `test_install.py`. Implement baseline preflight, manifest, atomic replacement, recovery journal, isolated smoke and guarded restoration. Load `systematic-debugging`, `tdd-workflow`. Validate `python3 ../../run_tests.py test_install`. Depends on T1 and T15.
- T17 (I, R1–R35). Add `test_integration.py`, `docs/operations.md`, `docs/verification.md`. Exercise all 30 numbered scenarios through CLI, hooks and fake backend processes. Review the complete diff independently, fix findings through the owning package and rerun affected checks. Load `code-review`, `verification-loop`. Validate `python3 ../../run_tests.py` with discovery and record totals. Depends on T5, T15–T16.
- T18 (I, R27–R35). Use `docs/operations.md` for the authorized release. Run fake-HOME install, smoke, rollback and reinstall, then preflight actual targets. Install only under the authorized release scope, verify a fresh Claude session in Herdr against a disposable project and preserve the backup. Load `verification-loop`. Validate `harness doctor --json`, the R34 journey and `harness stats --last 50`. Record unavailable real checks explicitly. Depends on T17 and independent acceptance of the Critical changes.
- T19 (I, R34–R35). Complete `docs/verification.md` and the Vietnamese handoff with evidence categories, architecture diagram, example requests, commands, limitations, backup path, exact rollback command and restart guidance. Load `verification-loop`. Validate `python3 ../../run_tests.py` and reconcile every requirement with recorded evidence. Depends on T18.

A, B, C and D may start independent contract-based work after T2. Merge their behavior through I in phase order. T6, T9, T12 and T15 are sequential integration checkpoints. Changes to shared contracts go through I before dependent work continues.

## Changes

First version. The specification preserves the existing three-round failure policy, distinguishes asynchronous app launch from completed work, and replaces the prototype's unsafe budget and installation assumptions with locked accounting and recoverable release operations.