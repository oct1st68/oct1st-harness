"""Keep the main session from doing the coding while another engine still has quota.

Per user prompt the main session may change up to MAX_FILES code files and MAX_LINES lines.
Past that, edits are denied unless agy and every Codex account are under the threshold.
Subagents are never limited. `harness gate off` (run by the user) disables it.
"""
import ast
import difflib
import os
import re
import shlex
import tempfile
import warnings
from pathlib import Path

import harness as h

MAX_FILES, MAX_LINES = 2, 30
CODE = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cc",
        ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".sh", ".lua", ".sql", ".css", ".scss", ".html", ".vue",
        ".svelte", ".qml", ".dart", ".ipynb"}
OFF = h.STATE / "gate-off"


def counter(session):
    return h.STATE / "gate" / (Path(str(session)).name + ".json")


def exempt(path):
    """Notes, config, the harness itself and temp files are the main session's to edit."""
    p = Path(os.path.realpath(os.path.expanduser(path)))
    if p.suffix.lower() not in CODE:
        return True
    roots = (Path.home() / ".claude", Path("/tmp"), Path(tempfile.gettempdir()))
    return any(p.is_relative_to(Path(os.path.realpath(r))) for r in roots)


def changed_lines(tool, args):
    if tool == "Edit":
        return max(len(args.get("old_string", "").splitlines()), len(args.get("new_string", "").splitlines()))
    if tool == "NotebookEdit":
        return len(args.get("new_source", "").splitlines())
    new = args.get("content", "").splitlines()
    try:
        old = Path(args.get("file_path", "")).read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return len(new)
    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal")


def check(event):
    """Return (decision, reason) or None."""
    tool, args = event.get("tool_name"), event.get("tool_input") or {}
    path = args.get("file_path") or args.get("notebook_path")
    if tool not in ("Edit", "Write", "NotebookEdit") or not path:
        return None
    if event.get("agent_id") or os.environ.get("HARNESS_ROLE") == "worker" or OFF.exists() or exempt(path):
        return None
    state = counter(event.get("session_id"))
    files = h.read_json(state, {})
    files[path] = files.get(path, 0) + changed_lines(tool, args)
    if len(files) <= MAX_FILES and sum(files.values()) <= MAX_LINES:
        h.write_json(state, files)
        return None
    engine, reason = h.pick_engine()
    if engine == "claude":
        return None
    return "deny", (f"Phiên chính chỉ sửa nhỏ (tối đa {MAX_FILES} file, {MAX_LINES} dòng mỗi yêu cầu). "
                    f"Giao việc này cho worker ({reason}): gọi skill `flow`, rồi chạy `{worker_command(event, engine, reason)}`; "
                    "Nếu lệnh hỏng, chạy lại `harness worker`. Không lách bằng cách ghi file qua Bash. "
                    "Người dùng có thể tắt cổng bằng `harness gate off`.")


def reset(event):
    counter(event.get("session_id")).unlink(missing_ok=True)


def command(argv):
    action = argv[0] if argv else "status"
    if action == "off":
        h.STATE.mkdir(parents=True, exist_ok=True)
        OFF.touch()
    elif action == "on":
        OFF.unlink(missing_ok=True)
    elif action != "status":
        print("harness gate on|off|status")
        return 2
    print("cổng giao việc: " + ("tắt" if OFF.exists() else "bật"))
    return 0


SHELL_TOKEN = re.compile(r"""(?:'[^']*'|"(?:\\[\s\S]|[^"\\])*"|\$\([^()]*\)|`[^`]*`|\\[\s\S]|[^\s'"\\;&|()<>])+|>>|>\||>&|<<<|<<-?|[;&|()<>\n]""")
SHELL_QUOTING = re.compile(r"""'[^']*'|"(?:\\[\s\S]|[^"\\])*"|\\[\s\S]""")
SHELL_VARIABLE = re.compile(r"\$(?:\{([a-zA-Z_][a-zA-Z_0-9]*)\}|([a-zA-Z_][a-zA-Z_0-9]*))")
SHELL_ASSIGNMENT = re.compile(r"([a-zA-Z_][a-zA-Z_0-9]*)=(.*)", re.DOTALL)
CODEX_COMMAND = "harness codex exec -s workspace-write -m gpt-6.2-sol"
WORKER_COMMANDS = {
    "pi": 'harness pi -p --no-session -na --model {model} "$(cat "$PACKET")" < /dev/null',
    "agy": f"HARNESS_ROLE=worker harness agy -p <packet> --model {h.AGY_WORKER_MODEL} --mode accept-edits --sandbox --new-project",
    "codex": CODEX_COMMAND,
}


RESEARCH_COMMAND = (f'cd "$(mktemp -d)" && HARNESS_ROLE=researcher harness agy -p "$(cat <packet>)" '
                    f"--model {h.AGY_RESEARCH_MODEL} --sandbox --new-project < /dev/null > <report>")
SEARCH_TOOL = re.compile(r"WebSearch|mcp__.*(?:web_?search.*|firecrawl_(?:developer_|gov_)?search)", re.I)


def check_search(event):
    try:
        if ("HARNESS_ROLE" in os.environ or OFF.exists() or h.pick_verifier()[0] != "agy"
                or h.tracker_module().recently_failed("agy")):
            return None
        command = h.pane_command().replace("<role>", "researcher") if h.herdr_main(event) else RESEARCH_COMMAND
        return "deny", (f"Tìm web thì giao agy: ghi câu hỏi vào packet rồi chạy `{command}`. "
                        "Nếu bạn là subagent không có Bash, trả câu hỏi về cho phiên chính. "
                        "Đọc một URL đã biết thì dùng WebFetch như thường.")
    except Exception:
        return None


def worker_command(event, engine, reason):
    if h.herdr_main(event):
        return h.pane_command()
    return WORKER_COMMANDS.get(engine, CODEX_COMMAND).format(model=reason)


def python_path(node, paths):
    if isinstance(node, ast.Name):
        return paths.get(node.id)
    if isinstance(node, ast.Call) and node.args:
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
        if name == "Path":
            parts = [python_path(arg, paths) for arg in node.args]
            if all(part is not None for part in parts):
                return os.path.join(*parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, right = python_path(node.left, paths), python_path(node.right, paths)
        if left is not None and right is not None:
            return os.path.join(left, right)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value


def python_targets(source):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
    except SyntaxError:
        return
    paths = {}

    def visit(node):
        for child in ast.iter_child_nodes(node):
            yield from visit(child)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = python_path(node.value, paths)
            for target in targets:
                if isinstance(target, ast.Name):
                    paths[target.id] = value
        if not isinstance(node, ast.Call):
            return
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        receiver = python_path(func.value, paths) if isinstance(func, ast.Attribute) else None
        if name in ("write_text", "write_bytes"):
            yield receiver
        if name == "open":
            keywords = {kw.arg: kw.value for kw in node.keywords}
            mode_index = 0 if receiver is not None else 1
            positional_mode = node.args[mode_index] if len(node.args) > mode_index else None
            mode = keywords.get("mode", positional_mode)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) & set("wax+"):
                file = keywords.get("file", node.args[0] if node.args else None)
                yield receiver if receiver is not None else python_path(file, paths)

    yield from visit(tree)


def inplace_targets(prog, args):
    inplace, has_script, options = False, False, True
    files = []
    operands = iter(args)
    for arg in operands:
        if options and arg == "--":
            options = False
        elif options and arg in ("--expression", "--file"):
            next(operands, None)
            has_script = True
        elif options and arg.startswith("--"):
            inplace |= arg == "--in-place" or arg.startswith("--in-place=")
            has_script |= arg.startswith(("--expression=", "--file="))
        elif options and arg.startswith("-") and arg != "-":
            for index, flag in enumerate(arg[1:], 1):
                if flag in ("e", "f"):
                    if index == len(arg) - 1:
                        next(operands, None)
                    has_script = True
                    break
                if flag == "i":
                    inplace = True
                    break
                if flag == "I" and prog == "perl":
                    if index == len(arg) - 1:
                        next(operands, None)
                    break
        elif has_script:
            files.append(arg)
        else:
            has_script = True
    if inplace:
        yield from files


def command_targets(words, heredocs, cwd, *, include_combined=False):
    words = h.strip_prefix(words)
    if not words:
        return
    prog, args = Path(words[0]).name, words[1:]
    if prog == "tee":
        yield from ((cwd, arg) for arg in args if not arg.startswith("-"))
    elif prog in ("sed", "perl"):
        yield from ((cwd, path) for path in inplace_targets(prog, args))
    elif re.fullmatch(r"python(?:\d+(?:\.\d+)?)?|node(?:js)?", prog):
        if prog.startswith("python") and "-m" in args:
            return
        for index, arg in enumerate(args[:-1]):
            if arg in ("-c", "-e", "--eval", "-p", "--print"):
                source = args[index + 1]
                break
        else:
            source = next((heredocs[arg] for arg in args if arg in heredocs), "")
        if prog.startswith("python"):
            yield from ((cwd, path) for path in python_targets(source) if path)
        else:
            pattern = r"""\bconst\s+(?P<name>[\w$]+)\s*=\s*|\b(?:writeFile|appendFile)(?:Sync)?\s*\(\s*"""
            value = r"""(?:(?P<quote>['"`])(?P<path>[^\n]*?)(?P=quote)|(?P<ref>[\w$]+)\s*(?=,))"""
            paths = {}
            for match in re.finditer(f"(?:{pattern}){value}", source):
                path = match["path"] if match["quote"] else paths.get(match["ref"])
                if match["name"]:
                    paths[match["name"]] = path
                elif path:
                    yield cwd, path
    elif prog in ("bash", "sh", "zsh"):
        for index, arg in enumerate(args[:-1]):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", arg):
                yield from bash_targets(args[index + 1], cwd, include_combined=include_combined)
                return
        for arg in args:
            if arg in heredocs:
                yield from bash_targets(heredocs[arg], cwd, include_combined=include_combined)


def shell_tokens(command, heredocs):
    pending = []
    delimiter = None
    pos = 0
    while pos < len(command):
        char = command[pos]
        if command.startswith("\\\n", pos):
            pos += 2
            continue
        if char in " \t":
            pos += 1
            continue
        if char == "#":
            end = command.find("\n", pos)
            pos = len(command) if end < 0 else end
            continue
        match = SHELL_TOKEN.match(command, pos)
        if not match:
            break
        token = SHELL_QUOTING.sub(
            lambda part: part[0] if part[0].startswith("'") else part[0].replace("\\\n", ""),
            match[0],
        )
        pos = match.end()
        if not token:
            continue
        if delimiter:
            key = f"__harness_heredoc_{len(heredocs)}__"
            end_word = shlex.split(token)[0]
            pending.append((key, end_word, delimiter == "<<-"))
            heredocs[key] = ""
            delimiter = None
            yield key
        else:
            if token in ("<<", "<<-"):
                delimiter = token
            if token == "\n":
                for key, end_word, strip_tabs in pending:
                    body = []
                    while pos < len(command):
                        line, newline, rest = command[pos:].partition("\n")
                        pos = len(command) - len(rest)
                        if strip_tabs:
                            line = line.lstrip("\t")
                        if line == end_word:
                            break
                        body.append(line + newline)
                    heredocs[key] = "".join(body)
                pending.clear()
            yield token


def shell_word(token, variables):
    def expand(segment, quote):
        return SHELL_VARIABLE.sub(lambda match: quote(variables[match[1] or match[2]])
                                  if (match[1] or match[2]) in variables else match[0], segment)

    def double_quote(value):
        return value.replace("\\", "\\\\").replace('"', '\\"')

    parts = []
    end = 0
    for match in SHELL_QUOTING.finditer(token):
        parts.append(expand(token[end:match.start()], shlex.quote))
        part = match[0]
        if part.startswith('"'):
            part = re.sub(r"\\[\s\S]|[^\\]+", lambda item: item[0] if item[0].startswith("\\")
                          else expand(item[0], double_quote), part)
        parts.append(part)
        end = match.end()
    parts.append(expand(token[end:], shlex.quote))
    return shlex.split("".join(parts))[0]


def bash_targets(command, cwd, *, include_combined=False):
    heredocs = {}
    tokens = list(shell_tokens(command, heredocs))
    words, redirect = [], None
    scopes = []
    variables = dict(os.environ)
    variables["TMPDIR"] = os.environ.get("TMPDIR") or tempfile.gettempdir()
    conditional = False
    for token in tokens + ["\n"]:
        if token == "[[" and not words and redirect is None:
            conditional = True
        elif conditional:
            if token == "]]":
                conditional = False
        elif token in (";", "&", "|", "(", ")", "\n"):
            assignments = words[1:] if words and words[0] == "export" else words
            matches = [SHELL_ASSIGNMENT.fullmatch(word) for word in assignments]
            if matches and all(matches):
                variables.update((match[1], match[2]) for match in matches)
            elif words and words[0] == "cd" and len(words) == 2:
                cwd = cwd / os.path.expanduser(words[1])
            else:
                yield from command_targets(words, heredocs, cwd, include_combined=include_combined)
            if token == "(":
                scopes.append((cwd, variables.copy()))
            elif token == ")" and scopes:
                cwd, variables = scopes.pop()
            words, redirect = [], None
        elif token in (">", ">>", ">|", ">&", "<", "<<", "<<-", "<<<"):
            redirect = token
        else:
            word = shell_word(token, variables)
            if redirect in (">", ">>", ">|") or (
                include_combined and redirect == ">&" and word != "-" and not word.isdecimal()
            ):
                yield cwd, word
            elif redirect in ("<<", "<<-") or redirect is None:
                words.append(word)
            redirect = None


def bash_code_path(cwd, target):
    tmpdir = os.environ.get("TMPDIR") or tempfile.gettempdir()
    if any(marker in str(cwd) or marker in target for marker in ("$", "`")):
        return False
    path = cwd / os.path.expanduser(target)
    if Path(os.path.normpath(path)).is_relative_to("/dev"):
        return False
    resolved = path.resolve()
    if resolved.is_relative_to(Path(tmpdir).resolve()):
        return False
    if resolved.is_relative_to((Path.home() / ".cache").resolve()):
        return False
    return not exempt(path)


def check_delegation(event):
    try:
        if OFF.exists():
            return None
        args = event.get("tool_input") or {}
        if event.get("tool_name") == "Bash":
            if event.get("agent_id") or os.environ.get("HARNESS_ROLE") == "worker":
                return None
            cwd = Path(event.get("cwd") or os.getcwd())
            if any(bash_code_path(base, path) for base, path in bash_targets(args.get("command", ""), cwd)):
                engine, reason = h.pick_engine()
                if engine in WORKER_COMMANDS:
                    return "deny", f"Phiên chính không ghi mã qua Bash khi {engine} còn quota. Chạy `{worker_command(event, engine, reason)}`."
            return None
        role = args.get("subagent_type") or ""
        if role in ("general-purpose", "claude", "", "pstack:poteto-agent", "worker"):
            pick, commands = h.pick_engine, WORKER_COMMANDS
        elif role in ("reviewer", "verifier", "researcher"):
            pick, commands = h.pick_verifier, {"agy": RESEARCH_COMMAND if role == "researcher" else "harness agy"}
        else:
            return None
        engine, reason = pick()
        if engine in commands and (engine == "pi" or not h.tracker_module().recently_failed(engine)):
            command = commands[engine].format(model=reason) if engine == "pi" else commands[engine]
            return "deny", f"Giao việc này cho {engine}. Chạy `{command}`."
    except Exception:
        return None
