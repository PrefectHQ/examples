"""Load only the two pinned analysis scripts from Dagster's migration skill."""

import hashlib
import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path
from types import ModuleType

REVISION = "d42e0aedd1e6fea0b008436a2cbcf097296e52db"
_URL = "https://github.com/dagster-io/skills.git"
_SCRIPTS = "plugins/dagster/skills/migrating-airflow-to-dagster/scripts"
_SHA256 = {
    "inventory": "dab61dd50923d458a4969a332f17f8cde1a8b1d32f0e32da3432911c22215814",
    "plan": "9b799999b4453eb1fccf1d473a215a55ce029bcc3832701b8711247aa1f72608",
}


def _git(cwd: Path, *args: str) -> bytes:
    # Ignore an inherited checkout and keep partial clones offline during show.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    try:
        return subprocess.check_output(
            ["git", *args], cwd=cwd, env=env, stderr=subprocess.PIPE, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(
            f"git {args[0]} failed loading dagster-io/skills at {REVISION}. "
            "Check Git and network access, or supply a local clone containing that commit."
        ) from exc


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_dagster_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load {path.name} from the migration skill.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_skill(repo: Path | None = None) -> tuple[ModuleType, ModuleType]:
    """Return inventory and plan. A local Git clone skips the download."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        if repo is None:
            repo = root
            _git(repo, "init", "--quiet")
            _git(repo, "fetch", "--quiet", "--depth=1", "--no-tags", _URL, REVISION)

        # Verify both scripts before executing either. Never use working-tree files.
        for name, digest in _SHA256.items():
            source = _git(repo, "show", f"{REVISION}:{_SCRIPTS}/{name}.py")
            if hashlib.sha256(source).hexdigest() != digest:
                raise ValueError(f"SHA-256 mismatch for {name}.py at {REVISION}.")
            (root / f"{name}.py").write_bytes(source)

        return _load(root / "inventory.py"), _load(root / "plan.py")
