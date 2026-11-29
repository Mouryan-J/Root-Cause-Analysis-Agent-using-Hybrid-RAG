"""Metadata stamped on every results file, so each number traces to a commit."""
from __future__ import annotations

import hashlib
import subprocess
from datetime import UTC, datetime

from rootcause.rag.loader import DATA_DIR

REPO_ROOT = DATA_DIR.parent


def _git(*args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10)
        return out.stdout.strip()
    except Exception:
        return ""


def code_fingerprint() -> str:
    """sha256 over every .py file under src/ and scripts/ (path + bytes, line endings
    normalized). Recompute it on a later commit to prove which code produced a result
    file, even when the run itself started from uncommitted changes."""
    digest = hashlib.sha256()
    for path in sorted([*REPO_ROOT.joinpath("src").rglob("*.py"), *REPO_ROOT.joinpath("scripts").glob("*.py")]):
        digest.update(path.relative_to(REPO_ROOT).as_posix().encode())
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def run_metadata(**extra) -> dict:
    return {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": _git("rev-parse", "HEAD"),
        # True when src/ or scripts/ had uncommitted changes when the run started.
        "git_dirty": bool(_git("status", "--porcelain", "--", "src", "scripts")),
        "code_fingerprint": code_fingerprint(),
        **extra,
    }
