# Installed workflow baseline

Staging matched installed bytes for all 28 Git-tracked files under `live/`. The manifest records SHA-256, permission bits, symlink targets and resolved paths relative to HOME, as well as six absent paths for new runtime modules. No installed entries or parent directories in the inventory were symlinks. The private backup is `.baseline-backup-58yijkro/` (mode 0700, ignored by Git). Its file hashes and modes were checked against the manifest.

Installed settings contain harness hooks for PreToolUse, PostToolUse, SessionStart, SessionEnd, UserPromptSubmit, SubagentStart, SubagentStop and Stop. SessionStart has two hook groups, one referencing the harness. Settings, caches and active state are outside the file inventory.

The staged role definitions match the installed copies. The Planner requires planning for multi-step work. The current Herdr guidance requires reference acknowledgement, and the role adapter distinguishes blocking legacy panes from app terminals with asynchronous relay. The provider selectors use role, account and cooldown rules. Claude, Codex, Copilot, agy, Pi and Herdr were present on PATH. Provider launches, accounts and quotas were outside this check.

The reference prototype has an argparse CLI, a bounded-read counter and a batch executor. Its counter locks the file it replaces, batch uses HEAD as the worktree base, and the installer patches live files directly. The reference installer and test script were left unexecuted.

The legacy sample has 50 rows, 38 with positive failure rounds, 59 failure rounds and 101 findings. The sample was read without rewriting it.

The test runner copies staged harness files into a disposable HOME under the repository, with separate scratch space outside the Git checkout. The distinction preserves the existing `/tmp` exemptions and avoids injecting the staging Git root into Herdr trust fixtures. The subprocess starts with an explicit environment and uses fake providers supplied by the existing tests. From `live/harness/`, `python3 ../../run_tests.py test_harness test_herdr_role` ran 87 tests successfully on Python 3.15.3.
