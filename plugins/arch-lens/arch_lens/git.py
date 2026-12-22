"""The branch delta, always measured against the merge-base.

Diffing against a local `main` that is behind its remote inflates the delta with every
file merged upstream since the last pull, so the base is resolved to a merge-base SHA once
and every diff below compares the working tree against it.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path


class Git:
    def __init__(self, repo_root: Path):
        self.repo_root = repo_root

    def run(self, *args: str, check: bool = False) -> str:
        completed = subprocess.run(
            ["git", *args], cwd=self.repo_root, capture_output=True, text=True
        )
        if check and completed.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {completed.stderr.strip()}")
        return completed.stdout if completed.returncode == 0 else ""

    def resolve_base(self, preferred: str | None) -> tuple[str, str]:
        candidates = [preferred] if preferred else ["origin/main", "main", "origin/master", "master"]
        for candidate in candidates:
            sha = self.run("merge-base", candidate, "HEAD").strip()
            if sha:
                return candidate, sha
        raise RuntimeError(
            f"no merge-base between HEAD and {' / '.join(candidates)}; pass --base <ref>"
        )

    def changed_files(self, base_sha: str, include_untracked: bool = False) -> tuple[list[str], list[str]]:
        """-> (present, deleted). A rename counts as a deletion and an addition, so a plan that
        moves a file can be held to both halves."""
        names = set(self.run("diff", "--name-only", "--no-renames", "-z", base_sha).split("\0"))
        if include_untracked:
            names |= set(self.run("ls-files", "--others", "--exclude-standard", "-z").split("\0"))
        present, deleted = [], []
        for name in sorted(names - {""}):
            (present if (self.repo_root / name).is_file() else deleted).append(name)
        return present, deleted

    def files_containing(self, text: str, ref: str | None = None) -> list[str]:
        found = self.run("grep", "-l", "-z", "-F", "-e", text, *([ref] if ref else [])).split("\0")
        return sorted(name.removeprefix(f"{ref}:") for name in found if name)

    def show(self, ref: str, path: str) -> str:
        return self.run("show", f"{ref}:{path}")

    def changed_line_ranges(self, base_sha: str, path: str) -> list[tuple[int, int]]:
        ranges = []
        for hunk in re.finditer(
            r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", self.run("diff", "-U0", base_sha, "--", path), re.M
        ):
            start = int(hunk.group(1))
            length = 1 if hunk.group(2) is None else int(hunk.group(2))
            if length > 0:
                ranges.append((start, start + length - 1))
        return ranges

    def describe(self) -> dict[str, str]:
        return {
            "branch": self.run("rev-parse", "--abbrev-ref", "HEAD").strip(),
            "head": self.run("rev-parse", "--short", "HEAD").strip(),
        }
