# Models outside Claude Code

Outside Herdr, roles on `pi`, `codex` or `agy` are Bash calls from the parent, with no relay agent. Write the task to a temp file, include the role rules from `~/.claude/agents/<role>.md`, and run long calls in the background.

**Run every Codex call as `harness codex exec ...`**, with the same arguments as `codex exec`. It picks a ChatGPT account under the usage threshold first. Exit code 2 means every account is full. For a worker, rerun `harness worker` to choose the fallback. A researcher stops and reports it. `arch` falls back to its Claude agent; `scout` has no fallback.

**`worker`.** Before each `worker` task run `harness worker`. It prints one engine name. It tries `pi` with `teamorouter/deepseek-flash-1214`, then `codex` (GPT-6.2 Sol), `agy` (Helium), and `claude` (the `worker` agent on Sonnet), in that order. Pi keeps the worker until it has failed three runs in a row; one or two failures retry Pi, and a success resets the count. The count expires 30 minutes after the newest failure, and a Pi that is not installed is skipped at once. The other three engines are skipped when their latest run in the past 30 minutes failed, which is why they only take over once Pi is stalled. At 20% quota remaining or less, it tries another Codex account or falls back to the next engine. A model the user names wins over this order. If a run fails, check `git diff` for a half-finished edit and tell the next worker what is already done. Tell external workers not to commit or push, and include the `NO COMMENTS` line from the task packet.

For Pi, `harness worker --model` prints the full model ID, empty for the other engines. `harness pi` records failures automatically. Run the picker again after a failure.

```bash
MODEL=$(harness worker --model) && test -n "$MODEL" &&
  cd "$REPO" && harness pi -p --no-session -na --model "$MODEL" "$(cat "$PACKET")" < /dev/null > "$REPORT"
```

```bash
HARNESS_ROLE=worker harness codex exec -s workspace-write -m gpt-6.2-sol -C "$REPO" -o "$REPORT" - < "$PACKET"
```

```bash
cd "$REPO" && HARNESS_ROLE=worker harness agy -p "$(cat "$PACKET")" --model gemini-helium-high --mode accept-edits --sandbox --new-project < /dev/null > "$REPORT"
```

**`scout`.** It runs on GitHub Copilot CLI and nowhere else; that is the only place this account offers a usable model. Use `--model auto` and `--allow-all`, so no tool, path or URL prompts the user:

```bash
cd "$REPO" && HARNESS_ROLE=scout copilot -p "$(cat "$PACKET")" --model auto --no-auto-update --allow-all < /dev/null
```

Auto picks the model itself (today `mai-code-2-flash`) and may escalate to GPT-6 Luna; a named model is refused by this account. The agent writes `$REPORT` itself. There is no Claude fallback: when `copilot` is missing or the run fails, report that and launch nothing else.

**`arch`.** Read-only on Codex `gpt-6.2-sol`; the same exit 2 falls back to the Claude `arch` agent (`claude-opus-5-6`).

```bash
cd "$REPO" && HARNESS_ROLE=arch harness codex exec -s read-only -m gpt-6.2-sol -o "$REPORT" - < "$PACKET"
```

**`planner`.** Runs on GPT-6.3 Astra through `codex`; when the run fails or exits 2, use the Claude `planner` agent (Opus). Put `~/.claude/agents/planner.md` and the spec so far in the packet. The report is the spec: save it as `spec.md`.

```bash
HARNESS_ROLE=planner harness codex exec -s read-only -m gpt-6.3-astra -C "$REPO" -o "$REPORT" - < "$PACKET"
```

**`verifier`.** If the repo permits agy for verification, run `harness verifier`; it prints `agy` (Neon) or `claude`. Put `~/.claude/agents/verifier.md`, the flow to check and the spec in the packet. Neon only runs commands on agy's allow-list and has no browser tools here: the parent runs what it cannot and passes the output. If the check needs a browser, or the report shows a denied command or no real run, use the Claude `verifier` agent and say so. A report without observed output is not a pass.

```bash
cd "$REPO" && HARNESS_ROLE=verifier harness agy -p "$(cat "$PACKET")" --model gemini-4-neon-low --sandbox --new-project < /dev/null > "$REPORT"
```

**`reviewer`.** If the repo permits agy for review, run `harness verifier`; `agy` means Neon, `claude` means the Claude `reviewer` agent. Put `~/.claude/agents/reviewer.md`, the success criteria, the full `git diff`, new files and test output in the packet: Neon cannot be relied on to run commands. A verdict that cites no `path:line` from the diff is not a review; use the Claude agent and say so.

```bash
cd "$REPO" && HARNESS_ROLE=reviewer harness agy -p "$(cat "$PACKET")" --model gemini-4-neon-low --sandbox --new-project < /dev/null > "$REPORT"
```

**`researcher`.** Every web search goes here, including one-off lookups. A hook refuses `WebSearch` and the Firecrawl search tools while `agy` has quota; opening a known URL with `WebFetch` is still fine. Run it from an empty temp directory so it cannot touch the repo. Its sandbox can refuse a page fetch while the answer still cites that URL: open the sources a decision depends on. When `agy` is out of quota or returns nothing, fall back to `codex` (`gpt-6.2-sol`) with live web search enabled through `-c 'web_search="live"'` rather than the Claude `researcher` agent. If no Codex account is usable (exit 2), stop and report it.

```bash
cd "$(mktemp -d)" && HARNESS_ROLE=researcher harness agy -p "$(cat "$PACKET")" --model gemini-helium-medium --sandbox --new-project < /dev/null > "$REPORT"
```

```bash
cd "$(mktemp -d)" && HARNESS_ROLE=researcher harness codex exec -c 'web_search="live"' -s workspace-write -m gpt-6.2-sol -o "$REPORT" - < "$PACKET"
```

- After an external worker, run `harness comments "$REPO"`. A listed comment goes back to the worker to delete.
- Run `git status` before and after. One writer per file, external workers included.
- Codex in `workspace-write` normally has no network; the parent installs packages.
- Run `agy` as `harness agy` so the side pane sees it. It only runs commands on its own allow-list. It exits 0 even when a permission is denied: check the report and the diff.
- Never pass `--dangerously-skip-permissions` or `--dangerously-bypass-approvals-and-sandbox`.
- Outside Herdr, send each worker diff to Reviewer with the success criteria and paths of new files. Inside Herdr, [flow](../SKILL.md) determines when review is required.
