import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main(modules):
    repo = Path(__file__).resolve().parent
    harness = repo / "live" / "harness"
    python = Path(sys.executable).resolve()
    with (
        tempfile.TemporaryDirectory(prefix="flow-tests-home-", dir="/tmp") as directory,
        tempfile.TemporaryDirectory(prefix="flow-tests-", dir="/tmp") as scratch,
    ):
        home = Path(directory)
        env = {
            "HOME": str(home),
            "FLOW_TEST_ROOT": str(repo),
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "TMPDIR": scratch,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(map(str, (harness, repo))),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        for key, relative in {
            "HARNESS_HOME": ".claude/harness",
            "HARNESS_CODEX_ACCOUNTS": ".codex-accounts",
            "CODEX_HOME": ".codex",
            "CLAUDE_CONFIG_DIR": ".claude",
            "XDG_CACHE_HOME": ".cache",
            "XDG_CONFIG_HOME": ".config",
            "XDG_DATA_HOME": ".local/share",
            "XDG_STATE_HOME": ".local/state",
            "XDG_RUNTIME_DIR": "runtime",
        }.items():
            path = home / relative
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            env[key] = str(path)
        installed = Path(env["HARNESS_HOME"])
        for source in harness.iterdir():
            if source.is_file() and not source.is_symlink():
                shutil.copy2(source, installed / source.name)
        suites = [(installed, modules)] if modules else [
            (installed, ["discover"]),
            (repo, ["discover"]),
        ]
        for cwd, tests in suites:
            result = subprocess.run([python, "-m", "unittest", *tests], cwd=cwd, env=env)
            if result.returncode:
                return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
