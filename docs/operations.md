# Flow harness operations

## Task commands

Use `harness doctor --json` to check the backend, module files and executable paths. In Herdr, read the Herdr reference before launching or collecting roles. Use `harness task list --json` to see saved tasks.

`harness task create --project PATH --request FILE --acceptance FILE --facts FILE --json` computes the lane. The request is Markdown. Acceptance is a JSON array of objects with `id` and `check`. Facts can specify `task_type`, `difficulty`, `scope`, `risk`, `runtime` and `checks`. Instant returns a policy decision without creating a task. Use `--lane` to raise the initial lane.

Read the task version with `harness task show ID --json`. Send a plan with `harness task update ID --version N --operation OP --file EVENT.json`. The event has `type: "plan_set"` and a payload containing `steps` keyed by step ID. Workers require owned paths. Dependencies refer to step IDs. Send a `phase_changed` event to move the task to `ready`.

`harness dispatch ID --parallel --limit 2` reserves eligible steps and runs them. Use `harness dispatch ID --collect STEP` after a turn finishes. Reviewers and verifiers use the integrated worktree fingerprint. Use `harness task resume ID --version N --operation OP --file OBSERVATIONS.json` after interruption. Start with an empty JSON object if the harness can inspect the terminals and current reports. Preserve partial edits and check any terminal with uncertain delivery before retrying. When the backend cannot confirm the terminal's status, use `harness task abandon ID STEP --version N --operation OP --yes` to release an uncertain step after checking its diff and taking responsibility for any terminal that may still be running.

Advance the task to `checking` when implementation is complete. Include a `lead` step with the Lead's decisions and evidence in its scope. Dispatch maps Lead and investigator steps to Scout and supplies the report template. For manual roles, import the archived report with `harness task evidence ID --version N --operation UNIQUE --file REPORT`. The report requires the task ID, integrated revision and role check results. The launcher receipt supplies its role, actor and content hash. Use `harness task finish ID --version N --operation OP --revision REV` when the required evidence has been collected for that fingerprint. A repeated finish uses the saved ledger entry. Cancel with `harness task cancel ID --version N --operation OP` and create a linked attempt with `harness task reopen ID --version N --operation OP`.

`harness worktree create ID --project PATH --base REF` requires a clean source repository. Use `harness worktree status ID` to see the recorded path and fingerprint. Cleanup requires a clean inactive worktree and `harness worktree cleanup ID --yes`. `harness task cleanup` previews expired task artifacts. Add `--yes` to apply.

Read the ledger with `harness stats --last 50`, optionally grouped by `--by-model` or `--by-lane`. Use `harness failures --group-by cause` and `harness optimize --suggest` for outcomes by failure cause and cohort suggestions. `harness dispatch ID --no-history` uses the configured model order.

## Install and rollback

From the staging checkout, run `python3 run_tests.py`. Exercise `python3 install.py --home FAKE_HOME` from a baseline populated with the recorded files and modes. The installer prints the backup directory. Use `python3 rollback.py --home FAKE_HOME --backup BACKUP` to restore it. Both flags take absolute paths in operational use.

The installer checks the baseline before replacing runtime files. It installs dependencies before the entry points and replaces each file atomically. Installed hooks, session data, ledger and provider settings live outside the replacement list. Backups are private under `HOME/.flow-releases/`. Rollback checks hashes and symlink topology before restoring files. It refuses post-install edits by default. With `--force`, it saves changed files and modes under `BACKUP/local-edits/` before restoring. A later install can upgrade a matching release. Roll back the newest release first to restore its predecessor. Rollback can also recover a release whose manifest is still installing.

The Lead owns deployment. Retain the printed backup path, allow running roles to finish before release and open a fresh lead session for the actual Herdr smoke check.
