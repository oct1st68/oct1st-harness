import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from task_state import Blocked, Conflict, atomic_write, file_lock, load, task_dir


def workspace_lock(state, root):
    identity = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()
    return file_lock(Path(state) / "workspaces" / f"{identity}.lock")


def _git(project, *args):
    result = subprocess.run(["git", "--literal-pathspecs", "-C", str(project), *args],
                            capture_output=True, check=False, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Git command failed")
    return result.stdout


def _line(project, *args):
    return os.fsdecode(_git(project, *args).rstrip(b"\n"))


def _root(project):
    return Path(_line(Path(project).resolve(), "rev-parse", "--show-toplevel")).resolve()


def _entries(project, *options, paths=()):
    return [os.fsdecode(name) for name in _git(project, *options, "-z", "--", *paths).split(b"\0") if name]


def inspect(project):
    root = _root(project)
    staged = _entries(root, "diff", "--cached", "--name-only")
    unstaged = _entries(root, "diff", "--name-only")
    untracked = _entries(root, "ls-files", "--others", "--exclude-standard")
    return {
        "project": str(root), "git_common_dir": _line(root, "rev-parse", "--path-format=absolute", "--git-common-dir"),
        "branch": _line(root, "rev-parse", "--abbrev-ref", "HEAD"),
        "head": _line(root, "rev-parse", "HEAD"),
        "staged": staged, "unstaged": unstaged, "untracked": untracked,
        "dirty": bool(staged or unstaged or untracked),
    }


def fingerprint(project, paths=()):
    root = _root(project)
    scope = []
    for entry in paths:
        path = Path(entry)
        lexical = Path(os.path.abspath(root / path))
        if not lexical.is_relative_to(root) or not lexical.parent.resolve().is_relative_to(root):
            if lexical != root:
                raise ValueError("fingerprint path is outside worktree")
        scope.append(str(lexical.relative_to(root)))
    scope = sorted(set(scope))
    digest = hashlib.sha256()

    def add(data):
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)

    add(_git(root, "rev-parse", "HEAD"))
    flags = ("--binary", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
    add(_git(root, "diff", "--cached", *flags, "--", *scope))
    add(_git(root, "diff", *flags, "--", *scope))
    caches = ("__pycache__/", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/")
    excludes = tuple(f"--exclude={cache}" for cache in caches)
    for name in sorted(_entries(root, "ls-files", "--others", "--exclude-standard", *excludes, paths=scope)):
        path = root / name
        add(os.fsencode(name))
        if path.is_symlink():
            add(b"symlink")
            add(os.fsencode(os.readlink(path)))
        elif path.is_file():
            add(b"executable" if path.stat().st_mode & 0o111 else b"file")
            with path.open("rb") as handle:
                add(hashlib.file_digest(handle, "sha256").digest())
    return digest.hexdigest()


def _mapping(state, task_id):
    return task_dir(state, task_id) / "worktree.json"


def _path(state, task_id):
    return Path(state).resolve() / "worktrees" / task_id


def create(state, project, task_id, base):
    task = load(state, task_id)
    source = inspect(project)
    root = Path(source["project"])
    declared = task["workspace"].get("project")
    if not declared or Path(declared).resolve() != root:
        raise Conflict("task mapped to another project")
    if not isinstance(base, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", base):
        raise ValueError("invalid base")
    commit = _line(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    if source["dirty"]:
        raise Blocked("resolve uncommitted dependencies before creating a worktree")
    mapping = _mapping(state, task_id)
    destination = _path(state, task_id)
    branch = f"flow/{task_id}"
    with file_lock(Path(state) / "worktree.lock"):
        if mapping.exists():
            current = status(state, task_id)
            if current["base"] != commit:
                raise Conflict("task already mapped to a different base")
            return current
        if destination.resolve() != destination or destination.exists():
            raise Conflict("worktree path already exists or is redirected")
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _git(root, "worktree", "add", "-b", branch, str(destination), commit)
        record = {"task_id": task_id, "project": str(root), "path": str(destination),
                  "branch": branch, "base": commit, "git_common_dir": source["git_common_dir"]}
        atomic_write(mapping, json.dumps(record) + "\n")
        return status(state, task_id)


def status(state, task_id):
    mapping = _mapping(state, task_id)
    if mapping.is_symlink():
        raise Conflict("worktree mapping is redirected")
    record = json.loads(mapping.read_text(encoding="utf-8"))
    wanted = _path(state, task_id)
    if record["task_id"] != task_id or Path(record["path"]) != wanted or wanted.resolve() != wanted:
        raise Conflict("worktree is not owned by this task")
    current = inspect(wanted)
    if (current["project"] != str(wanted) or current["git_common_dir"] != record["git_common_dir"]
            or current["branch"] != f"flow/{task_id}" or record["branch"] != current["branch"]):
        raise Conflict("worktree identity changed")
    return {**current, **record, "revision": fingerprint(wanted)}


def cleanup(state, task_id, *, authorized=False):
    if authorized is not True:
        raise Blocked("worktree cleanup requires authorization")
    with workspace_lock(state, _path(state, task_id)), file_lock(Path(state) / "worktree.lock"):
        current = status(state, task_id)
        task = load(state, task_id)
        if current["dirty"] or any(step["state"] in {"reserved", "running", "uncertain"} for step in task["steps"].values()):
            raise Blocked("worktree has changes or active steps")
        root = Path(current["project"])
        if inspect(root)["git_common_dir"] != current["git_common_dir"]:
            raise Conflict("source repository changed")
        _git(root, "worktree", "remove", current["path"])
        _mapping(state, task_id).unlink()
        return {**current, "removed": True}
