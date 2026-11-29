"""G02 D12: opt-in live smoke against a real GitHub repository — never prints the token.

Skipped by default so ``check.sh``/CI stay network-free. Enable explicitly:

    POSTEL_GITHUB_LIVE=1 \
    POSTEL_GITHUB_LIVE_CREDENTIALS=$HOME/.git-credentials \
    uv run python -m pytest -rs tests/test_github_live.py

or pass ``POSTEL_GITHUB_LIVE_TOKEN`` directly. The repo defaults to this project's own public
repository and can be overridden with ``POSTEL_GITHUB_LIVE_REPO=owner/name``.

What it proves (acceptance criterion 6 / D12): a **real** GitHub repository's metadata, tree,
README, commits and branches are fetched **through the adapter** (not ``curl``), and the token does
not appear in any value the smoke returns or prints. The spec/PR evidence pastes this run's tail.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from postel_studio.remote.github.adapter import GitHubReadAdapter
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.security.redact import contains_secret

LIVE = os.environ.get("POSTEL_GITHUB_LIVE") == "1"
REPO = os.environ.get("POSTEL_GITHUB_LIVE_REPO", "postel-studio/postel-studio")

pytestmark = pytest.mark.skipif(
    not LIVE,
    reason="live smoke disabled: set POSTEL_GITHUB_LIVE=1 (opt-in; network)",
)

_CREDENTIAL_LINE = re.compile(r"https://([^:]+):([^@]+)@github\.com")


def _token_from_credentials(path: Path) -> str | None:
    """Extract a GitHub token without ever printing the file or the token."""
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _CREDENTIAL_LINE.match(line)
        if match is not None:
            return match.group(2)
    return None


def _load_token() -> str:
    direct = os.environ.get("POSTEL_GITHUB_LIVE_TOKEN")
    if direct:
        return direct
    path = os.environ.get("POSTEL_GITHUB_LIVE_CREDENTIALS")
    if not path:
        pytest.skip("no POSTEL_GITHUB_LIVE_TOKEN / POSTEL_GITHUB_LIVE_CREDENTIALS provided")
    token = _token_from_credentials(Path(path))
    if token is None:
        pytest.skip("the credentials file has no github.com entry")
    return token


def test_real_repository_reads_through_the_adapter() -> None:
    token = _load_token()
    owner, _, name = REPO.partition("/")
    assert owner and name, f"POSTEL_GITHUB_LIVE_REPO must be owner/name, got {REPO!r}"
    adapter = GitHubReadAdapter(
        owner,
        name,
        token_provider=lambda: token,
        transport=UrllibTransport(timeout=30.0),
    )

    repo = adapter.get_repo()
    assert repo.name == name
    assert repo.owner.lower() == owner.lower()
    assert repo.default_branch

    refs = adapter.list_refs()
    assert refs, "a real repository must expose at least one ref"
    assert any(ref.name == repo.default_branch for ref in refs)

    tree = adapter.get_tree(repo.default_branch)
    paths = {entry.path for entry in tree}
    assert repo.default_branch in {ref.name for ref in refs}
    assert "README.md" in paths

    readme = adapter.get_readme(repo.default_branch)
    assert readme.path
    assert readme.text

    commits = adapter.list_commits(repo.default_branch)
    assert commits.items, "a real repository must expose commits"

    # D12: nothing this smoke touches may carry the token, and no value we assert on does.
    # Note: a commit sha is 40 hex characters — the same shape as a classic OAuth access token, so
    # the redactor deliberately over-redacts it (D5). The smoke therefore keeps shas out of the
    # "must look token-free" blob while still asserting the real token is absent from every field.
    summary = {
        "repo": repo.id,
        "refs": [f"{ref.kind}:{ref.name}" for ref in refs[:5]],
        "readme_path": readme.path,
        "tree_size": len(tree),
        "latest_commit_message": commits.items[0].message,
    }
    rendered = json.dumps(summary, ensure_ascii=False)
    assert token not in rendered
    assert not contains_secret(rendered)
    for value in (
        repo.id,
        readme.text[:100],
        commits.items[0].message,
        commits.items[0].sha,
        *[ref.name for ref in refs[:5]],
    ):
        assert token not in value
