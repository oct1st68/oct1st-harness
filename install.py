import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


REPO = Path(__file__).resolve().parent
BASELINE = json.loads((REPO / "baseline.json").read_text(encoding="utf-8"))
MODULES = (
    "policy.py", "routing.py", "stats.py", "task_state.py", "worktree.py", "dispatch.py",
    "tracker.py", "gate.py", "enforce.py", "lead.py", "dashboard.html", "dash.py",
)
FILES = {f".claude/harness/{name}": f"live/harness/{name}" for name in MODULES}
FILES.update({
    ".claude/agents/planner.md": "live/agents/planner.md",
    ".agents/AGENTS.md": "live/AGENTS.md",
    ".claude/skills/flow/references/herdr.md": "live/skills/flow/references/herdr.md",
    ".claude/skills/flow/references/external-models.md": "live/skills/flow/references/external-models.md",
    ".claude/skills/flow/SKILL.md": "live/skills/flow/SKILL.md",
    ".claude/harness/herdr_role.py": "live/harness/herdr_role.py",
    ".claude/harness/harness.py": "live/harness/harness.py",
})


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, data, mode=0o600):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def record(path, home):
    resolved = path.resolve()
    if not resolved.is_relative_to(home):
        raise ValueError(f"target outside HOME: {path}")
    if not path.exists() and not path.is_symlink():
        return None
    info = {
        "resolved": str(resolved.relative_to(home)),
        "symlink": os.readlink(path) if path.is_symlink() else None,
        "mode": oct(stat.S_IMODE(resolved.stat().st_mode)),
    }
    if resolved.is_file():
        info["sha256"] = digest(resolved.read_bytes())
    elif not resolved.is_dir():
        raise ValueError(f"unsafe file type: {path}")
    return info


@contextmanager
def locked(home):
    root = home / ".flow-releases"
    if root.resolve() != root:
        raise ValueError("release directory is redirected")
    root.mkdir(mode=0o700, exist_ok=True)
    if stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise ValueError("release directory must have mode 0700")
    fd = os.open(root / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield root


def save(backup, manifest):
    atomic(backup / "manifest.json", json.dumps(manifest, indent=2).encode())


def check_directories(home):
    for relative, expected in BASELINE["directories"].items():
        if record(home / relative, home) != expected:
            raise ValueError(f"directory changed: {relative}")


def _matches_topology(actual, expected):
    if actual is None:
        return expected is None
    return expected is not None and all(actual.get(key) == expected.get(key) for key in ("resolved", "symlink"))


def validate_manifest(manifest):
    if manifest.get("schema") != 1 or set(manifest["files"]) != set(FILES):
        raise ValueError("invalid release manifest")
    for relative, entry in manifest["files"].items():
        before = BASELINE["files"].get(relative)
        after = entry["after"]
        topology = before or {"resolved": relative, "symlink": None, "mode": "0o644"}
        original = entry["before"]
        if (not manifest.get("previous") and original != before
                or any(after.get(key) != topology[key] for key in ("resolved", "symlink", "mode"))
                or original and not _matches_topology(original, topology)):
            raise ValueError(f"invalid manifest entry: {relative}")


def _restore(home, backup, manifest, *, recovery=False, force=False):
    check_directories(home)
    entries = list(manifest["files"].items())
    for relative, entry in entries:
        actual = record(home / relative, home)
        before, after = entry["before"], entry["after"]
        if recovery and actual in (before, after):
            continue
        if actual == after:
            continue
        if force and _matches_topology(actual, after) and actual.get("sha256"):
            saved = backup / "local-edits" / relative
            saved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if saved.exists() and digest(saved.read_bytes()) != actual["sha256"]:
                raise ValueError(f"another local edit is already backed up: {relative}")
            atomic(saved, (home / actual["resolved"]).read_bytes(), int(actual["mode"], 8))
            continue
        raise ValueError(f"cannot restore changed target: {relative}")
    for relative, entry in entries:
        before = entry["before"]
        if before and digest((backup / "before" / relative).read_bytes()) != before["sha256"]:
            raise ValueError(f"backup hash mismatch: {relative}")
    manifest["phase"] = "restoring"
    manifest["force"] = force
    save(backup, manifest)
    for relative, entry in reversed(entries):
        before, after = entry["before"], entry["after"]
        path = home / relative
        if record(path, home) == before:
            continue
        if before is None:
            path.unlink()
            sync_dir(path.parent)
        else:
            data = (backup / "before" / relative).read_bytes()
            atomic(home / before["resolved"], data, int(before["mode"], 8))
    manifest["phase"] = "rolled_back"
    save(backup, manifest)


def _recover(home, root):
    for path in sorted(root.glob("release-*/manifest.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest["phase"] in {"installing", "restoring"}:
            validate_manifest(manifest)
            _restore(home, path.parent, manifest, recovery=True, force=manifest.get("force", False))


def smoke(installed_home=None):
    with tempfile.TemporaryDirectory(prefix="flow-install-smoke-") as directory:
        home = Path(directory)
        destination = home / ".claude/harness"
        destination.mkdir(parents=True)
        for relative, source in FILES.items():
            target = home / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = installed_home / relative if installed_home else REPO / source
            target.write_bytes(staged.read_bytes())
        env = {"HOME": str(home), "PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run([sys.executable, str(destination / "harness.py"), "doctor", "--json"],
                                env=env, capture_output=True, text=True, check=True)
        if not all(json.loads(result.stdout)["modules"].values()):
            raise ValueError("installed module missing")
        env["HC_TERMINAL_ID"] = "t1"
        project = home / "project"
        project.mkdir()
        subprocess.run(["git", "init", "-q", str(project)], env=env, capture_output=True, text=True, check=True)
        harness = [sys.executable, str(destination / "harness.py"), "hook"]
        event = {"session_id": "release-smoke", "cwd": str(project)}
        subprocess.run([*harness, "prompt"], env=env, input=json.dumps({**event, "prompt": "/flow"}),
                       capture_output=True, text=True, check=True)
        reference = home / ".claude/skills/flow/references/herdr.md"
        packet = home / "packet-worker.md"
        packet.write_text("probe")
        for name, args in (
            ("Read", {"file_path": str(reference)}),
            ("Read", {"file_path": str(packet)}),
            ("Bash", {"command": "hc wait --children any --timeout 540"}),
            ("Bash", {"command": "harness doctor --json"}),
            ("Bash", {"command": f"python3 {destination / 'herdr_role.py'} worker {packet} --cwd {project}"}),
        ):
            result = subprocess.run([*harness, "pretool"], env=env,
                                    input=json.dumps({**event, "tool_name": name, "tool_input": args}),
                                    capture_output=True, text=True, check=True)
            if result.stdout:
                raise ValueError(f"installed hook refused {name}: {result.stdout.strip()}")


def previous_release(root):
    records = []
    for file in root.glob("release-*/manifest.json"):
        manifest = json.loads(file.read_text(encoding="utf-8"))
        if manifest["phase"] == "installed":
            validate_manifest(manifest)
            records.append((file.parent.name, manifest))
    parents = {manifest.get("previous") for _, manifest in records}
    current = [(name, manifest) for name, manifest in records if name not in parents]
    if len(current) > 1:
        raise ValueError("multiple active release histories")
    return current[0] if current else (None, None)


def install(home):
    home = Path(home).resolve(strict=True)
    with locked(home) as root:
        _recover(home, root)
        check_directories(home)
        entries, content = {}, {}
        previous, previous_manifest = previous_release(root)
        for relative, source in FILES.items():
            before = previous_manifest["files"][relative]["after"] if previous else BASELINE["files"].get(relative)
            if relative not in BASELINE["absent"] and before is None:
                raise ValueError(f"path has no recorded baseline: {relative}")
            if record(home / relative, home) != before:
                raise ValueError(f"installed target changed: {relative}")
            data = (REPO / source).read_bytes()
            content[relative] = data
            after = {**(before or {"resolved": relative, "symlink": None, "mode": "0o644"}),
                     "sha256": digest(data)}
            entries[relative] = {"before": before, "after": after}
        smoke()
        backup = Path(tempfile.mkdtemp(prefix="release-", dir=root))
        for relative, entry in entries.items():
            before = entry["before"]
            if before:
                path = backup / "before" / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic(path, (home / before["resolved"]).read_bytes())
        manifest = {"schema": 1, "phase": "installing", "previous": previous, "applied": [], "files": entries}
        save(backup, manifest)
        try:
            for relative, entry in entries.items():
                if record(home / relative, home) != entry["before"]:
                    raise ValueError(f"installed target changed: {relative}")
                after = entry["after"]
                atomic(home / after["resolved"], content[relative], int(after["mode"], 8))
                manifest["applied"].append(relative)
                save(backup, manifest)
            smoke(home)
        except BaseException:
            _restore(home, backup, manifest, recovery=True)
            raise
        manifest["phase"] = "installed"
        save(backup, manifest)
        return backup


def rollback(home, backup, *, force=False):
    home = Path(home).resolve(strict=True)
    with locked(home) as root:
        backup = Path(backup)
        if backup.resolve().parent != root or backup.is_symlink() or not backup.name.startswith("release-"):
            raise ValueError("backup is outside the release directory")
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        validate_manifest(manifest)
        if manifest["phase"] in {"installing", "restoring"}:
            _restore(home, backup, manifest, recovery=True, force=force or manifest.get("force", False))
        elif manifest["phase"] == "installed" and previous_release(root)[0] == backup.name:
            _restore(home, backup, manifest, force=force)
        else:
            raise ValueError("release is not the current installation")
        return backup


def main(*, restore=False):
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    if restore:
        parser.add_argument("--backup", type=Path, required=True)
        parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        result = rollback(args.home, args.backup, force=args.force) if restore else install(args.home)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
