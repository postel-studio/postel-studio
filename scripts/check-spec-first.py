#!/usr/bin/env python3
"""Guard for 09 §1.1: the first commit of a slice branch must be its spec commit.

The docs/pytest/layers gates cannot see commit order, and 09 §2.4 forbids rewriting
history to hide a violation. So the guard is a read-only command you run **before**
pushing a slice branch:

    python scripts/check-spec-first.py                            # base = origin/main
    python scripts/check-spec-first.py --base <sha> --head <sha>   # pinned history / tests

Exit 0 = first commit is `docs(sN): …` and touches `docs/design/issues/SNN-*.md`.
Exit 1 = violation (prints the offending commit); exit 2 = git/ref problem.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

SPEC_SUBJECT = re.compile(r"^docs\(s\d+\):", re.IGNORECASE)
SPEC_PATH = re.compile(r"^docs/design/issues/S\d+-.+\.md$")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main", help="ref to compare against")
    parser.add_argument("--head", default="HEAD", help="ref whose commits are inspected")
    parser.add_argument("--repo", default=".", help="git worktree to inspect")
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    try:
        base = git(repo, "rev-parse", args.base).strip()
        head = git(repo, "rev-parse", args.head).strip()
        commits = git(repo, "rev-list", "--reverse", f"{base}..{head}").split()
    except RuntimeError as exc:
        print(f"spec-first: {exc}", file=sys.stderr)
        return 2
    if not commits:
        print("spec-first: no commits after base; nothing to check")
        return 0
    first = commits[0]
    subject = git(repo, "show", "-s", "--format=%s", first).strip()
    paths = git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", first).splitlines()
    spec_paths = [path for path in paths if SPEC_PATH.match(path)]
    print(f"base: {base}  head: {head}")
    print(f"first commit: {first[:10]} {subject}")
    print(f"spec files in first commit: {spec_paths or 'none'}")
    if SPEC_SUBJECT.match(subject) and spec_paths:
        print("✅ 09 §1.1 spec-first OK")
        return 0
    print(
        "❌ 09 §1.1: the first commit must be `docs(sN): …` and land the slice spec "
        "in docs/design/issues/ (09 §2.4: fix by an additive commit, never by rebasing)"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
