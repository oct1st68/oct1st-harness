"""In herdr the lead session only delegates: reading project files and editing them belong to the roles."""
from contextlib import contextmanager
import fcntl
import glob
import itertools
import json
import os
import re
import stat
import tempfile
from pathlib import Path

import enforce
import gate
import harness as h

VISUAL = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf"}
READERS = {"cat", "bat", "head", "tail", "less", "more", "nl", "tac", "strings", "xxd", "pdftotext", "diff"}
SCRIPTED = {"sed", "awk", "gawk", "grep", "egrep", "fgrep", "rg", "ag", "jq", "yq"}
FINDERS = {"find", "fd", "tree"}
WALKERS = FINDERS | {"rg", "ag"}
OPENERS, CLOSERS = {"{", "for", "while", "until", "if", "case"}, {"}", "done", "fi", "esac"}
UNKNOWN = re.compile(r"\$[({]?[A-Za-z_]|`|\{[^{}]*,[^{}]*\}")
VALUE_FLAGS = {"grep": "ABCmefd", "egrep": "ABCmefd", "fgrep": "ABCmefd", "rg": "ABCmefgtTjM", "ag": "ABCmG", "awk": "Fvf",
               "gawk": "Fvf", "sed": "efl", "jq": "fL", "yq": "", "head": "nc", "tail": "ncs"}
LONG_VALUES = {"--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2, "--indent": 1, "--regexp": 1, "--file": 1,
               "--expression": 1, "--glob": 1, "--type": 1, "--lines": 1, "--bytes": 1}
REWRITES = ((r"\$'(?:\\.|[^'\\])*'", "x"), (r"(?<![\w$])[02-9]?>&(?:\d|-)", " "), (r"\|&", "|"), (r"\|\|", ";"), (r"&>>?|(?<![\w$])1>>?", " > "),
            (r"(?<![\w$])[2-9]>>?\s*[^\s;|&()]+", " "))
GIT_SUMMARY = re.compile(r"(?:-s$|--(?:no-patch|stat|shortstat|numstat|dirstat|name-only|name-status|summary|quiet|exit-code|check)\b.*)")


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
READ_DENIAL = ("deny", "Dùng Read với limit rõ ràng, tối đa 3 file và 300 dòng mỗi yêu cầu. Giao việc đọc rộng cho scout.")
SOURCE_SUFFIXES = gate.CODE | {".md", ".rst", ".txt", ".json", ".toml", ".yaml", ".yml", ".ini", ".css", ".html", ".xml", ".sql", ".c", ".h", ".cpp", ".hpp", ".rb", ".ex", ".exs", ".scala", ".lua", ".vue", ".svelte", ".sh", ".fish", ".zsh", ".graphql", ".proto", ".lock"}
SOURCE_NAMES = {"Dockerfile", "Makefile", "README", "LICENSE", "Gemfile", "Rakefile"}


def workspace(event):
    root = Path(event.get("cwd") or os.getcwd()).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Invalid workspace")
    home = Path.home().resolve()
    if root == home or root.is_relative_to(home / ".claude"):
        return root
    boundaries = {Path("/"), Path("/tmp"), Path(tempfile.gettempdir()).resolve(), home}
    return next((path for path in (root, *root.parents)
                 if path not in boundaries and (path / ".git").exists()), root)


def attachments(session):
    return h.STATE / "gate" / (str(session) + ".files")


@contextmanager
def request_lock(event):
    session = event.get("session_id")
    if not isinstance(session, str) or not IDENTIFIER.fullmatch(session):
        raise ValueError("Invalid session")
    directory = h.STATE / "gate"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / (session + ".read.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield directory / (session + ".read.json")


def read_request(path):
    data = json.loads(path.read_text())
    if (not isinstance(data, dict) or not isinstance(data.get("workspace"), str)
            or not isinstance(data.get("request_id"), str)
            or not isinstance(data.get("prompt_ids"), list)
            or not all(isinstance(value, str) for value in data["prompt_ids"])
            or type(data.get("lines")) is not int or not 0 <= data["lines"] <= 300
            or not isinstance(data.get("files"), list) or len(data["files"]) > 3
            or not all(isinstance(value, str) for value in data["files"])):
        raise ValueError("Invalid read budget")
    return data


def write_request(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temporary:
        name = Path(temporary.name)
        try:
            json.dump(data, temporary)
            temporary.flush()
            os.fsync(temporary.fileno())
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)


def on_prompt(event):
    if not h.herdr_main(event) or not enforce.user_prompt(event):
        return
    try:
        root = workspace(event)
        with request_lock(event) as path:
            try:
                prompt_ids = read_request(path)["prompt_ids"]
            except (FileNotFoundError, ValueError, KeyError):
                prompt_ids = []
            prompt_id = event.get("prompt_id")
            if prompt_id is not None:
                if type(prompt_id) not in {str, int}:
                    return
                prompt_id = json.dumps(prompt_id)
                if prompt_id in prompt_ids:
                    return
                prompt_ids.append(prompt_id)
            write_request(path, {
                "workspace": str(root), "request_id": prompt_id or os.urandom(16).hex(),
                "prompt_ids": prompt_ids, "files": [], "lines": 0,
            })
            session = event["session_id"]
            gate.counter(session).unlink(missing_ok=True)
            suffixes = "|".join(suffix[1:] for suffix in VISUAL)
            found = re.findall(rf"(?:file://)?((?:~|\.{{0,2}})?/?[^\s'\"<>]*(?:\\ [^\s'\"<>]*)*\.(?:{suffixes}))\b", event["prompt"], re.I)
            if found:
                known = h.read_json(attachments(session), [])
                named = [
                    str((Path(event["cwd"]) / Path(value.replace("\\ ", " ").removeprefix("@")).expanduser()).absolute())
                    for value in found
                ]
                h.write_json(attachments(session), [*known, *named][-50:])
    except (OSError, ValueError, RuntimeError, KeyError):
        return


def attached(event, path):
    cwd = Path(event.get("cwd") or os.getcwd())
    named = h.read_json(attachments(event.get("session_id")), [])
    return any(os.path.realpath(cwd / os.path.expanduser(name)) == str(path) for name in named)


def own(path):
    roots = {str(Path.home() / ".claude"), "/tmp", "/dev", "/proc", tempfile.gettempdir(),
             os.environ.get("TMPDIR") or "/tmp"}
    return any(path.is_relative_to(os.path.realpath(root)) for root in roots)


def named_path(cwd, raw):
    value = Path(raw).expanduser()
    if value.is_absolute() and value.is_relative_to(cwd):
        value = value.relative_to(cwd)
    return cwd.resolve() / value


def blocked(event, path, cwd=None):
    named = named_path(cwd or Path(event.get("cwd") or os.getcwd()), str(path))
    path = Path(os.path.realpath(named))
    if path.suffix.lower() in VISUAL:
        return not path.is_relative_to(os.path.realpath(Path.home() / ".claude")) and not attached(event, path)
    return not own(path) and not own(Path(os.path.normpath(named)))


def commands(command, cwd):
    """Simple commands of a shell line, with whether their output lands in a file and whether they read a pipe."""
    heredocs, variables = {}, {"TMPDIR": tempfile.gettempdir(), **os.environ}
    for pattern, replacement in REWRITES:
        command = re.sub(pattern, replacement, command)
    command = re.sub(r"\$\{(\w+):-([^{}]*)\}", lambda match: variables.get(match[1]) or match[2], command)
    found, groups, pipeline, last_group, folders = [], [], [], [], []
    words, inputs, redirect, saved, piped = [], [], None, False, False
    for token in [*gate.shell_tokens(command, heredocs), "\n"]:
        if token in (">", ">>", ">|", ">&", "<", "<<", "<<-", "<<<"):
            redirect = token
            continue
        if token not in (";", "&", "|", "(", ")", "\n"):
            word = gate.shell_word(token, variables)
            if redirect in (">", ">>", ">|"):
                saved = True
            elif redirect == "<":
                inputs.append(word)
            elif redirect is None:
                words.append(word)
            redirect = None
            continue
        first = next((word for word in words if word not in ("do", "then", "else", "!", "time")), "")
        assignments = [gate.SHELL_ASSIGNMENT.fullmatch(word) for word in words if word != "export"]
        if not words:
            if saved:
                pipeline = last_group
        elif first in CLOSERS:
            pipeline = found[groups.pop() if groups else 0:]
        elif all(assignments):
            variables.update((match[1], match[2]) for match in assignments)
        elif words[0] == "cd" and len(words) == 2:
            cwd = cwd / os.path.expanduser(words[1])
        else:
            if first in OPENERS:
                groups.append(len(found))
            if first == "for" and "in" in words[2:3] and len(words) > 3:
                variables[words[words.index("for") + 1]] = words[3]
            found.append({"words": h.strip_prefix(words), "inputs": inputs, "saved": False, "piped": piped, "cwd": cwd})
            pipeline = [*pipeline, found[-1]] if piped else [found[-1]]
            prog, *args = found[-1]["words"] or [""]
            saved = saved or piped and prog == "wc"
            if prog in ("bash", "sh", "zsh") and args[:1] and re.fullmatch(r"-[a-z]*c", args[0]):
                inner = commands(args[1], cwd) if len(args) > 1 else []
                found += inner
                pipeline += inner
        if saved:
            for item in pipeline:
                item["saved"] = True
        if token == "(":
            groups.append(len(found))
            folders.append(cwd)
        elif token == ")":
            cwd = folders.pop() if folders else cwd
            pipeline = last_group = found[groups.pop() if groups else 0:]
        if words or token != "\n":
            piped = token == "|"
        words, inputs, redirect, saved = [], [], None, False
    return found


def split_options(prog, args):
    """Return (operands, one-letter flags, long flags)."""
    short = VALUE_FLAGS.get(prog, "")
    operands, letters, names, items = [], set(), set(), iter(args)
    for arg in items:
        if arg == "--":
            operands += items
        elif not arg.startswith("-") or arg == "-":
            operands.append(arg)
        elif arg.startswith("--"):
            names.add(arg.partition("=")[0])
            for _ in range(LONG_VALUES.get(arg, 0)):
                next(items, None)
        else:
            for index, letter in enumerate(arg[1:], 2):
                letters.add(letter)
                if letter in short:
                    if index == len(arg):
                        next(items, None)
                    break
                if prog == "sed" and letter == "i":
                    break
    return operands, letters, names


def reads(item):
    """Paths whose content this command would print; an empty string stands for the working directory."""
    words = item["words"]
    if not words:
        return []
    prog, args = Path(words[0]).name, words[1:]
    if prog == "git":
        folder = ""
        while args[:1] and args[0].startswith("-"):
            folder = args[1] if args[0] == "-C" and len(args) > 1 else folder
            args = args[2:] if args[0] in ("-C", "-c") else args[1:]
        verb, rest = (args[0], args[1:]) if args else ("", [])
        if verb == "diff" and "--no-index" in rest:
            return [arg for arg in rest if not arg.startswith("-")]
        summary = any(GIT_SUMMARY.fullmatch(arg) for arg in rest)
        patch = verb == "log" and any(arg in ("-p", "-u", "--patch") for arg in rest)
        return [folder] if verb in ("blame", "grep", "cat-file") or patch or verb in ("diff", "show") and not summary else []
    if prog not in READERS | SCRIPTED | FINDERS:
        return []
    if prog == "find":
        args = args[:next((index for index, arg in enumerate(args) if index and arg.startswith("-")), len(args))]
    operands, letters, names = split_options(prog, args)
    if prog == "sed" and ("i" in letters or "--in-place" in names):
        return []
    searcher = "grep" in prog or prog == "rg"
    if searcher and (letters & {"q", "c"} or names & {"--quiet", "--count"}):
        return []
    scripted = letters & {"e", "f"} or names & {"--regexp", "--file", "--expression", "--from-file", "--files"}
    if prog == "fd" or prog in SCRIPTED and not scripted:
        operands = operands[1:]
    found = list(item["inputs"])
    for operand in map(os.path.expanduser, operands):
        unsure = UNKNOWN.search(operand) or re.search(r"\*\*", operand)
        if unsure:
            folder = os.path.dirname(operand[:unsure.start()])
            found.append(folder if os.path.isabs(folder) else "/tmp/x" if "/tmp/" in operand else "")
            continue
        target = os.path.join(item["cwd"], operand)
        if glob.has_magic(operand):
            found += itertools.islice(glob.iglob(operand if os.path.isabs(operand) else
                                                 os.path.join(glob.escape(str(item["cwd"])), operand)), 50)
        elif prog == "find" or os.path.exists(target):
            found.append(target)
    recursive = prog in WALKERS or searcher and (letters & {"r", "R"} or "--recursive" in names)
    if recursive and not operands and not (item["piped"] and prog not in FINDERS):
        found.append("")
    return found


def writes(event, command):
    base = Path(event.get("cwd") or os.getcwd())
    for cwd, target in gate.bash_targets(command, base):
        if target and not re.search(r"[$`]", f"{cwd}{target}"):
            path = Path(os.path.realpath(cwd / os.path.expanduser(target)))
            if path.exists() and not own(path):
                return True
    return False


def check(event):
    try:
        return verdict(event)
    except Exception:
        return None


def _baseline_verdict(event):
    tool, args = event.get("tool_name"), event.get("tool_input") or {}
    path = args.get("file_path") or args.get("notebook_path")
    if tool in ("Edit", "Write", "NotebookEdit") and path or tool == "Bash" and writes(event, args.get("command", "")):
        if tool == "Bash" or not own(Path(os.path.realpath(os.path.expanduser(path)))):
            return "deny", ("Trong herdr phiên chính không tự sửa file của project, kể cả một dòng. Ghi packet rồi giao "
                            f"`worker`: `{h.pane_command()}`; worker đang mở thì dùng `herdr_role.py send`.")
        return None
    if tool == "Read" and path:
        hit = path if blocked(event, path) else None
    elif tool in ("Grep", "Glob"):
        hit = "project" if blocked(event, args.get("path") or ".") else None
    elif tool == "Bash":
        base = Path(event.get("cwd") or os.getcwd())
        hit = next((path or str(item["cwd"]) for item in commands(args.get("command", ""), base) if not item["saved"]
                    for path in reads(item) if blocked(event, path, item["cwd"])), None)
    else:
        return None
    if hit is None:
        return None
    return "deny", (f"Trong herdr phiên chính chỉ giao việc, không tự đọc ({hit}). Cần biết code hay tài liệu: hỏi `scout`. "
                    "Duyệt diff: `reviewer`. Xem ảnh, PDF, giao diện: `verifier`. Role đang mở thì `herdr_role.py send <tên> \"câu hỏi\"`, "
                    f"chưa có thì `{h.pane_command()}`. Bạn chỉ đọc báo cáo và packet trong /tmp. "
                    "Không lách bằng python, node hay chép file ra /tmp.")


SECRET_NAMES = re.compile(
    r"^(?:\.env.*|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.claude\.json|"
    r"id_(?:rsa|ed25519|ecdsa|dsa)(?:\..*)?|.*\.(?:pem|key|p12|pfx))$", re.I,
)
SECRET_TOKENS = re.compile(
    r"(?:^|[._-])(?:passwords?|private[-_]?keys?|api[-_]?keys?|credentials?|secrets?|service[-_]account)(?=$|[._-])",
    re.I,
)
SECRET_DIRECTORIES = {".ssh", ".gnupg", ".aws", ".azure", ".codex-accounts"}
SECRET_DATA_SUFFIXES = {".json", ".yml", ".yaml", ".toml", ".txt", ".ini"}
SECRET_DATA_STEMS = re.compile(r"(?:^|[._-])(?:auth|accounts|tokens?)(?=$|[._-])", re.I)


def sensitive(event, value, cwd=None):
    if not value:
        return False
    root = workspace(event)
    named = (cwd or root) / Path(str(value)).expanduser()
    temporary_roots = {Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()}
    if os.environ.get("TMPDIR"):
        temporary_roots.add(Path(os.environ["TMPDIR"]).resolve())
    for path in (Path(os.path.abspath(named)), named.resolve()):
        parts = path.relative_to(root).parts if path.is_relative_to(root) else path.parts
        suffix = path.suffix.lower()
        temporary_markdown = suffix == ".md" and any(path.is_relative_to(base) for base in temporary_roots)
        if (SECRET_NAMES.fullmatch(path.name)
                or not temporary_markdown and SECRET_TOKENS.search(path.name)
                or suffix in SECRET_DATA_SUFFIXES and path.stem.lower() != "design-tokens"
                and SECRET_DATA_STEMS.search(path.stem)
                or SECRET_DIRECTORIES.intersection(parts[:-1])
                or path.parts[-3:] == (".config", "gh", "hosts.yml")
                or path.parts[-2:] == (".docker", "config.json")):
            return True
        if path == Path("/proc/self/environ") or path.is_relative_to("/proc") and path.name == "environ":
            return True
    return False


def _bounded_read(event, raw, args):
    named = named_path(Path(event.get("cwd") or os.getcwd()), raw)
    path = named.resolve()
    root = workspace(event)
    if path == enforce.HERDR_DOC.resolve() or path.is_relative_to(Path.home().resolve() / ".claude"):
        return False
    if not path.is_relative_to(root) and not named.is_relative_to(root):
        return False
    if path.suffix.lower() in VISUAL:
        return False
    if (named != path or ".." in named.parts or not path.is_relative_to(root)
            or path.suffix.lower() not in SOURCE_SUFFIXES and path.name not in SOURCE_NAMES):
        return READ_DENIAL
    if root == Path.home().resolve() and any(part.startswith(".") for part in path.relative_to(root).parts[:-1]):
        return READ_DENIAL
    try:
        info = path.stat()
    except OSError:
        return READ_DENIAL
    limit, offset = args.get("limit"), args.get("offset", 1)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or type(limit) is not int
            or not 1 <= limit <= 300 or type(offset) is not int or offset < 1):
        return READ_DENIAL
    try:
        with request_lock(event) as budget_path:
            try:
                data = read_request(budget_path)
            except FileNotFoundError:
                return ("deny", "Phiên này chưa có ngân sách Read. Ngân sách được tạo khi nhận yêu cầu tiếp theo từ người dùng.")
            files = set(data["files"]) | {str(path)}
            lines = data["lines"] + limit
            if data["workspace"] != str(root) or len(files) > 3 or lines > 300:
                return READ_DENIAL
            write_request(budget_path, dict(data, files=sorted(files), lines=lines))
    except (OSError, ValueError, KeyError):
        return READ_DENIAL
    return True


def _restricted_bash(event, command):
    root = Path(event.get("cwd") or os.getcwd()).resolve()
    for item in commands(command, root):
        words = [word for word in item["words"] if word]
        if words and Path(words[0]).name == "hc":
            action = next((word for word in words[1:] if not word.startswith("-")), "")
            if action == "send":
                return True
        if words and any(evidence_path(item["cwd"] / Path(path).expanduser())
                         for path in write_destinations(Path(words[0]).name, words[1:])):
            return True
        if any(sensitive(event, path, item["cwd"]) for path in reads(item) if path):
            return True
        if any(sensitive(event, word, item["cwd"]) for word in item["inputs"]):
            return True
    return any(sensitive(event, target, cwd) or evidence_path(cwd / Path(target).expanduser())
               for cwd, target in gate.bash_targets(command, root, include_combined=True) if target)


def write_destinations(program, args):
    if program not in {"cp", "mv", "install", "ln", "rsync"}:
        return []
    operands = []
    items = iter(args)
    for arg in items:
        if arg == "--":
            operands.extend(items)
            break
        if arg in {"-t", "--target-directory"}:
            return [next(items, "")]
        if arg.startswith("--target-directory="):
            return [arg.split("=", 1)[1]]
        if program != "rsync" and re.match(r"^-[a-zA-Z]*t", arg):
            return [arg.split("t", 1)[1] or next(items, "")]
        if not arg.startswith("-"):
            operands.append(arg)
    if program == "install" and any(arg == "--directory" or re.fullmatch(r"-[a-zA-Z]*d[a-zA-Z]*", arg)
                                    for arg in args):
        return operands
    if program == "ln" and len(operands) == 1:
        return ["."]
    return operands[-1:]


def evidence_path(path):
    state = h.STATE.resolve()
    lexical, resolved = Path(os.path.abspath(path)), path.resolve()
    if lexical.is_relative_to(Path(os.path.abspath(h.STATE))) or resolved.is_relative_to(state):
        return True
    return (resolved.parent.parent == Path("/tmp") and resolved.parent.name.startswith("herdr-role-")
            and resolved.name == "role.json")


def verdict(event):
    if not h.herdr_main(event):
        return None
    tool, args = event.get("tool_name"), event.get("tool_input") or {}
    raw = args.get("file_path") or args.get("notebook_path") or args.get("path")
    try:
        if raw and tool in {"Read", "Write", "Edit", "NotebookEdit", "Grep", "Glob"} and sensitive(event, raw):
            return "deny", "Không mở hoặc sửa đường dẫn chứa thông tin bí mật."
        if tool in {"Write", "Edit", "NotebookEdit"} and raw:
            path = Path(event.get("cwd") or os.getcwd()) / Path(raw).expanduser()
            if evidence_path(path):
                return "deny", "Dùng harness để cập nhật trạng thái task và thu báo cáo."
        if tool == "Read" and raw and blocked(event, raw):
            bounded = _bounded_read(event, raw, args)
            if bounded is not False:
                return None if bounded is True else bounded
        if tool == "Bash" and _restricted_bash(event, args.get("command", "")):
            return "deny", "Dùng bộ chuyển tiếp của herdr_role.py và tránh đường dẫn chứa thông tin bí mật."
    except (OSError, ValueError, TypeError, RuntimeError, KeyError):
        if tool == "Read" and raw and blocked(event, raw):
            return READ_DENIAL
    return _baseline_verdict(event)
