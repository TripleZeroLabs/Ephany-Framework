"""
Which release of the Framework this is.

VERSION is the release number. It is written here by hand when releasing, and
the release is tagged `v<VERSION>`. CI refuses a tag that does not match it.
It lives in the code rather than being read from the tag at runtime: a
release copied to a server without its git history still knows what it is.

The number follows MAJOR.MINOR.PATCH. While MAJOR is 0, a breaking API change
bumps MINOR; after 1.0 it bumps MAJOR. Clients compare against this, so a
change that can break one must change it.

The commit is read from git when available, so a server running between
releases can still be told apart from the release itself.
"""

import os
import subprocess
from functools import lru_cache
from pathlib import Path

VERSION = "0.2.0"

REPO_ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def commit():
    """
    The short hash of the running code, or None if it cannot be found.

    EPHANY_COMMIT wins when set, for a deploy that ships no .git directory.
    Read once per process: the code cannot change under a running server.
    """
    configured = os.getenv("EPHANY_COMMIT", "").strip()
    if configured:
        return configured
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None
