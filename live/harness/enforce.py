"""Two rules as hooks: the main session loads `flow` before anything else, and new code comments are refused.

`harness gate off` disables both, along with the size gate.
"""
import collections
import os
import re
import subprocess
from pathlib import Path

import gate
import harness as h

REMINDER = "Gọi skill `flow` bằng Skill tool trước khi làm bất cứ việc gì."
ALLOWED_FIRST = {"Skill", "ToolSearch"}

MARKERS = {"#": {".py", ".sh", ".rb"}, "//": {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java",
           ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".swift", ".scss", ".dart", ".qml", ".vue",
           ".svelte"}, "/*": {".js", ".jsx", ".ts", ".tsx", ".css", ".scss", ".c", ".h", ".cpp", ".java", ".go",
           ".rs", ".vue", ".svelte"}, "--": {".sql", ".lua"}, "<!--": {".html", ".vue", ".svelte"}}
STRINGS = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\\n])*`')
DIRECTIVE = re.compile(r"^(#!|(#|//|/\*|--|<!--)\s*(eslint|@ts-|ts-|@flow|prettier|biome|istanbul|c8 |noqa|type:|"
                       r"pylint|pragma|mypy|ruff|fmt:|shellcheck|go:|SPDX|Copyright|@vite))", re.I)


# ---- flow first

def marker(session):
    return h.STATE / "flow" / Path(str(session)).name


def mark(session):
    marker(session).parent.mkdir(parents=True, exist_ok=True)
    marker(session).touch()


def is_flow(event):
    args = event.get("tool_input") or {}
    return event.get("tool_name") == "Skill" and str(args.get("skill", "")).split(":")[-1] == "flow"


def check_flow(event):
    session = event.get("session_id")
    if "HARNESS_ROLE" in os.environ or event.get("agent_id") or not session:
        return None
    if is_flow(event):
        mark(session)  # also while the gate is off, so turning it on does not block a session that has flow
        return None
    if gate.OFF.exists():
        return None
    if event.get("tool_name") in ALLOWED_FIRST or marker(session).exists():
        return None
    return "deny", REMINDER


HERDR_DOC = Path.home() / ".claude" / "skills" / "flow" / "references" / "herdr.md"
HERDR_REMINDER = (f"Đang ở trong herdr. Trước khi giao việc, đọc lại {HERDR_DOC}, rồi mở worker thành terminal riêng "
                  "bằng `herdr_role.py`.")


def herdr_marker(session):
    return marker(str(session) + ".herdr")


def herdr_doc_read(session):
    try:
        return herdr_marker(session).read_text() == str(HERDR_DOC.stat().st_mtime_ns)
    except OSError:
        return not HERDR_DOC.exists()


def runs_role(command):
    try:
        parsed = [h.strip_prefix(words) for words in h.segments(command, {})]
    except ValueError:
        return False
    return any(
        words[:2] == ["harness", "dispatch"] or any(Path(word).name == "herdr_role.py" for word in words[:2])
        for words in parsed if words
    )


def check_herdr(event):
    session, args = event.get("session_id"), event.get("tool_input") or {}
    if not session or not h.herdr_main(event):
        return None
    tool, command = event.get("tool_name"), args.get("command", "")
    if tool == "Bash" and runs_role(command):
        if not herdr_doc_read(session):
            return "deny", HERDR_REMINDER
        if h.herdr_backend() == "herdr" and args.get("run_in_background") is not True:
            return "deny", "Chạy lại lệnh `herdr_role.py` này với `run_in_background: true`."
        return None
    whole_file = tool == "Read" and not args.get("offset") and not args.get("limit")
    if (whole_file and os.path.realpath(args.get("file_path", "")) == os.path.realpath(HERDR_DOC)
            or tool == "Bash" and re.search(r"\bcat\b[^|;&\n]*flow/references/herdr\.md", command)):
        herdr_marker(session).parent.mkdir(parents=True, exist_ok=True)
        herdr_marker(session).write_text(str(HERDR_DOC.stat().st_mtime_ns))
    return None


INJECTED_PREFIXES = ("<hc from=", "<task-notification", "[SYSTEM NOTIFICATION", "<system-reminder")
PASTE_OPEN = re.compile(r"""^<pasted_content(?:\s+(?:[^<>"']|"[^"]*"|'[^']*')*)?>""")


def user_prompt(event):
    prompt = event.get("prompt")
    if not isinstance(prompt, str) or event.get("agent_id"):
        return False
    body = PASTE_OPEN.sub("", prompt.lstrip(), count=1).lstrip()
    return not body.startswith(INJECTED_PREFIXES)


def on_prompt(event):
    """Return text to add to the context, or None."""
    session = event.get("session_id")
    if "HARNESS_ROLE" in os.environ or gate.OFF.exists() or not session:
        return None
    if (not h.herdr_main(event) or user_prompt(event)) and str(event.get("prompt", "")).lstrip().startswith("/flow"):
        mark(session)
    notes = [] if marker(session).exists() else [REMINDER]
    if h.herdr_main(event) and not herdr_doc_read(session):
        notes.append(HERDR_REMINDER)
    return "\n".join(notes) or None


def on_stop(event):
    """Return the reason to keep the turn going, or None. Asks once, so it cannot loop."""
    session = event.get("session_id")
    if ("HARNESS_ROLE" in os.environ or gate.OFF.exists() or event.get("stop_hook_active")
            or not session or marker(session).exists()):
        return None
    return REMINDER + " Sau đó xem lại câu trả lời theo `flow`."


def on_session_start(event):
    """The skill text is gone or summarised after these, so it has to be loaded again."""
    if event.get("source") in ("clear", "compact") and event.get("session_id"):
        marker(event["session_id"]).unlink(missing_ok=True)
        herdr_marker(event["session_id"]).unlink(missing_ok=True)


# ---- no new comments

def comments(text, suffix):
    found = []
    marks = [m for m, kinds in MARKERS.items() if suffix in kinds]
    for line in text.splitlines():
        bare = STRINGS.sub('""', line)
        at = [i for i in (bare.find(m) for m in marks) if i >= 0]
        if marks and "/*" in marks and bare.lstrip().startswith("* "):
            at.append(bare.index("*"))
        if not at:
            continue
        comment = bare[min(at):].strip()
        # `#` and `--` also appear inside words, as in $# or i--
        if comment.startswith(("#", "--")) and min(at) and not bare[min(at) - 1].isspace():
            continue
        if not DIRECTIVE.match(comment):
            found.append(comment[:80])
    return found


def added(old, new, suffix):
    extra = collections.Counter(comments(new, suffix)) - collections.Counter(comments(old, suffix))
    return list(extra.elements())


def check_comments(event):
    tool, args = event.get("tool_name"), event.get("tool_input") or {}
    path = args.get("file_path")
    if gate.OFF.exists() or tool not in ("Edit", "Write") or not path or gate.exempt(path):
        return None
    if tool == "Edit":
        old, new = args.get("old_string", ""), args.get("new_string", "")
    else:
        new = args.get("content", "")
        try:
            old = Path(path).read_text()
        except (OSError, UnicodeDecodeError):
            old = ""
    extra = added(old, new, Path(path).suffix.lower())
    if not extra:
        return None
    return "deny", "Không thêm comment vào code. Bỏ các dòng sau rồi sửa lại: " + " | ".join(extra[:5])


def scan(repo):
    """New comments in the working tree of `repo`, for code written outside Claude Code."""
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, errors="replace").stdout
    out = []
    top = git("rev-parse", "--show-toplevel").strip()
    if not top:
        return out
    names = git("diff", "HEAD", "--name-only", "-z").split("\0")
    names += git("ls-files", "--others", "--exclude-standard", "-z", "--full-name").split("\0")
    for name in sorted(set(filter(None, names))):
        path = Path(top) / name
        if path.suffix.lower() not in gate.CODE or not path.is_file():
            continue
        old = git("show", f"HEAD:{name}")
        out += [f"{name}: {c}" for c in added(old, path.read_text(errors="replace"), path.suffix.lower())]
    return out


def command(argv):
    found = scan(argv[0] if argv else os.getcwd())
    for line in found:
        print(line)
    print(f"{len(found)} comment mới" if found else "không có comment mới")
    return 1 if found else 0
