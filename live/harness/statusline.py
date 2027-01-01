#!/usr/bin/env python3
"""Claude Code status line. Bars show what is LEFT, and herdr-app gets the Claude quota from here."""
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import harness as h

USAGEBAR = Path.home() / ".local/bin/usagebar"
USAGEBAR_CONFIG = Path.home() / ".config/agent-usage"
CACHE = h.STATE / "codex-quota.json"
LOCK = h.STATE / "codex-quota.lock"
RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"


def theme_colors():
    """Colours of the active custom Claude Code theme, so the status line matches it."""
    name = str(h.read_json(Path.home() / ".claude" / "settings.json", {}).get("theme", ""))
    if not name.startswith("custom:"):
        return {}
    path = Path.home() / ".claude" / "themes" / (Path(name[7:]).name + ".json")
    return h.read_json(path, {}).get("overrides") or {}


THEME = theme_colors()
# The 256-colour numbers used below, mapped to theme tokens.
TOKENS = {99: "claude", 105: "claude", 141: "claude", 147: "claude", 183: "merged", 219: "merged", 209: "claude",
          216: "warning", 117: "suggestion", 153: "permission", 150: "success", 115: "success", 221: "warning",
          204: "error", 75: "permission", 243: "inactive", 240: "subtle", 238: "rate_limit_empty",
          237: "rate_limit_empty"}


def c(n, text):
    value = THEME.get(TOKENS.get(n), "")
    if len(value) == 7 and value.startswith("#"):
        try:
            r, g, b = (int(value[i:i + 2], 16) for i in (1, 3, 5))
            return f"\033[38;2;{r};{g};{b}m{text}{RESET}"
        except ValueError:
            pass
    return f"\033[38;5;{n}m{text}{RESET}"


SEP = c(238, "  │  ")
GRADIENT = (99, 105, 141, 147, 183, 219)


def brand(text):
    return "".join(c(GRADIENT[i * len(GRADIENT) // len(text)], ch) for i, ch in enumerate(text))


def bar(left, width=10):
    """`left` is 0-100. Green with plenty left, amber under half, red under 15%."""
    color = 115 if left >= 50 else 221 if left >= 15 else 204
    filled = round(left * width / 100)
    return c(color, "━" * filled) + c(237, "━" * (width - filled)) + " " + c(color, f"{left:>3.0f}%")


def countdown(resets_at, now=None):
    try:
        if isinstance(resets_at, str):
            resets_at = dt.datetime.fromisoformat(resets_at).timestamp()
        seconds = int(resets_at - (now or time.time()))
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    days, rest = divmod(seconds, 86400)
    hours, minutes = divmod(rest // 60, 60)
    return f"{days}d{hours:02d}h" if days else f"{hours}h{minutes:02d}m"


def gauge(window, used, resets_at):
    if used is None:
        return " " * 26
    left = max(0, min(100, 100 - used))
    reset = countdown(resets_at)
    return f"{c(243, window)} {bar(left)} " + c(240, f"{'↻ ' + reset if reset else '':<8}")


def row(name, color, cells):
    return "  " + c(color, f"{name:<9}") + "  ".join(cells)


def clean(text):
    """Names come from the file system and git: strip anything that could drive the terminal."""
    return "".join(ch for ch in str(text) if ch.isprintable())


def branch(cwd):
    out = h.run(["git", "-C", cwd, "branch", "--show-current"], 2)
    return clean(out.strip()) if out else ""


def share_limits(raw):
    if not USAGEBAR.is_file():
        return
    try:
        subprocess.run([USAGEBAR, "statusline"], input=raw, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=2, env={**os.environ, "HERDR_PLUGIN_CONFIG_DIR": str(USAGEBAR_CONFIG)})
    except (OSError, subprocess.SubprocessError):
        pass


def refresh_in_background(ttl=300):
    try:
        if time.time() - CACHE.stat().st_mtime < ttl:
            return
    except OSError:
        pass
    try:
        if time.time() - LOCK.stat().st_mtime < 60:
            return
    except OSError:
        pass
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.touch()
    subprocess.Popen([sys.executable, str(Path(__file__).with_name("harness.py")), "refresh"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def codex_rows():
    accounts = h.read_json(CACHE, [])
    active = h.read_json(h.CODEX_ACTIVE, {}).get("name", "main")
    if not accounts:
        return [row("codex", 216, [c(243, "đang đọc quota…")])]
    rows = []
    for a in sorted(accounts, key=lambda a: a.get("id") != active):
        cells = {}
        for lim in a.get("limits") or []:
            if isinstance(lim.get("percent"), (int, float)):
                window = "5h" if "5h" in lim.get("label", "") else "wk"
                cells[window] = gauge(window, lim["percent"] * 100, lim.get("resetsAt"))
        label = clean(a.get("id", "?"))
        on = label == active
        line = [cells.get("5h", gauge("5h", None, None)), cells.get("wk", gauge("wk", None, None)),
                c(115, "● " + label) if on else c(243, "○ " + label)]
        rows.append(row("codex" if on else "", 216, line))
    return rows


def agy_row():
    cells = {}
    for lim in h.read_json(h.STATE / "agy-quota.json", []):
        if isinstance(lim.get("percent"), (int, float)):
            window = "5h" if "5h" in lim.get("label", "") or "5-hour" in lim.get("label", "") else "wk"
            cells[window] = gauge(window, lim["percent"] * 100, lim.get("resetsAt"))
    if not cells:
        return row("agy", 75, [c(243, "đang đọc quota…")])
    return row("agy", 75, [cells.get("5h", gauge("5h", None, None)), cells.get("wk", gauge("wk", None, None))])


def render(data):
    model = clean((data.get("model") or {}).get("display_name") or "?")
    ctx = (data.get("context_window") or {}).get("used_percentage") or 0
    cost = (data.get("cost") or {}).get("total_cost_usd") or 0
    cwd = data.get("cwd") or os.getcwd()

    head = f" {c(183, '✶')} {BOLD}{brand('flow')}{RESET}  {c(117, model)}{SEP}{c(153, clean(os.path.basename(cwd) or cwd))}"
    name = branch(cwd)
    if name:
        head += " " + c(150, "⎇ " + name)
    head += SEP + c(243, f"${cost:.2f}")
    if h.overnight_active():
        head += SEP + c(183, "☾ qua đêm")

    context = row("context", 147, ["   " + bar(max(0, min(100, 100 - ctx)), 20)])
    limits = data.get("rate_limits") or {}
    cells = []
    for key, window in (("five_hour", "5h"), ("seven_day", "wk")):
        lim = limits.get(key) or {}
        cells.append(gauge(window, lim.get("used_percentage"), lim.get("resets_at")))
    if not limits:
        cells = [c(243, "quota hiện sau câu trả lời đầu")]
    return "\n".join((head, context, row("claude", 209, cells), *codex_rows(), agy_row()))


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    refresh_in_background()
    print(render(data), flush=True)
    if data.get("rate_limits"):
        share_limits(raw.encode())


if __name__ == "__main__":
    main()
