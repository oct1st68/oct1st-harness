# flow harness

Workflow setup for Claude Code in Herdr: the `flow` skill, role definitions, Python harness for delegation and task state, and installer for the installed files. Machine-specific settings, credentials, sessions, memory and runtime state stay outside this repo.

## Layout

- `live/harness/` - Python harness, hooks entry point, Herdr role launcher, dashboard, statusline, helper scripts and tests.
- `live/skills/flow/` - `flow` skill, Herdr and external-model references, and the MIT licence. The skill adapts pstack's Poteto mode; see `live/skills/flow/LICENSE`.
- `live/agents/` - planner, worker, reviewer, verifier, scout, researcher, arch and code-simplifier role prompts.
- `live/AGENTS.md` - shared instructions installed as `~/.agents/AGENTS.md` (the Claude `CLAUDE.md` points there).
- `install.py`, `rollback.py`, `baseline.json`, `run_tests.py`, `test_install.py`, `tests/fixtures/` - installer, rollback, baseline inventory and their tests.
- `docs/` - implementation notes and operations reference from the flow-v2 worktree.

`live/` mirrors the installed tree: `live/harness/` goes to `~/.claude/harness/`, `live/skills/flow/` to `~/.claude/skills/flow/`, `live/agents/` to `~/.claude/agents/`, and `live/AGENTS.md` to `~/.agents/AGENTS.md`.

## Requirements

- Python 3.11 or newer. The harness uses the standard library only.
- Git.
- A POSIX system (Linux or macOS) with `fcntl`.
- Claude Code and Herdr/herdr-app (`hc`) for live terminal roles; the statusline and dashboard expect the user's Herdr setup.
- Optional provider CLIs on `PATH` depending on role: `pi`, `codex`, `agy`, `copilot`.

## Install

The installer replaces only the files listed in `install.py` and expects the target to match `baseline.json` first. It writes a backup under `~/.flow-releases/`; `rollback.py` restores it unless local edits changed the target.

```bash
python3 run_tests.py
python3 install.py --home "$HOME"
python3 rollback.py --home "$HOME" --backup ~/.flow-releases/release-XXXX
```

`install.py` reads from `live/` in this repo. `settings.json`, `config.toml`, hooks, credentials and runtime state are not installed or modified. Wire `harness.py hook ...` in Claude Code settings separately if setting up a new machine.

Tests can run against the copied tree without touching the live install:

```bash
python3 run_tests.py test_harness test_herdr_role
```

## Permission prompts

The rules in `live/AGENTS.md` and `live/skills/flow/references/herdr.md` let the Claude lead answer other agents' permission prompts itself when the work serves the assigned task, deny what does not, and report what it approved. Approval is one-time only; "always allow" is never chosen. Critical actions still go to the user: irreversible delete or overwrite, force-push, unrequested push/merge/deploy, secrets or credentials, money, permission/hook/sandbox/trust changes, sending data to outside services, sudo or system-level changes, and anything the lead cannot fully see or understand. Folder trust prompts for folders the user or lead created under `~/Projects` (including their worktrees) stay with the lead; other trust prompts and "Hooks need review" go to the user. The lead never approves something its own rules forbid.

## Tests

```bash
python3 -m unittest discover -s live/harness -p 'test_*.py'
python3 -m unittest -v test_install
```

`run_tests.py` copies `live/harness/` into a temporary HOME and runs the selected modules there.
