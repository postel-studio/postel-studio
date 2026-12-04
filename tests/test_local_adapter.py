"""G06: the offline local git adapter against **real** temporary repositories.

No mocks: every fixture below is created by running the real ``git`` executable, and every
comparison uses the ``git`` CLI as ground truth (09 §1.3, CONTRIBUTING "真实行为优先"). The one
place a fake appears is the PATH shim in the offline tests — it logs argv and then executes the real
git, so the assertion is about the process boundary, not about our own bookkeeping.

Structure:

- fixtures build the boundary-matrix repositories (normal, empty, bare, detached, linked worktree,
  deleted, not-a-repository) with deterministic author dates;
- ``_cli_*`` helpers re-derive the expected answer from the CLI (tree / refs / commits / blob text);
- the tests are grouped by acceptance criterion; the tests that ``tests/test_reverse_checks.py``
  injects a defect into are marked with ``🔄`` so they are easy to find.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from postel_studio.gitops import repo as gitops
from postel_studio.remote import (
    READ_ONLY_CAPABILITIES,
    CreatePullRequestInput,
    FileContent,
    LocalGitAdapter,
    MarkerEnvelope,
    Page,
    RefKind,
    RemoteError,
    RemoteErrorKind,
    ReviewEvent,
    ReviewSubmission,
    TreeEntryType,
    encode_cursor,
    query_fingerprint,
)
from postel_studio.remote import local as local_mod

REAL_GIT = shutil.which("git")
assert REAL_GIT is not None, "G06 needs the real git executable (real-subprocess tests)"

REPO_ROOT = Path(__file__).resolve().parents[1]
LOCAL_SOURCE = REPO_ROOT / "src" / "postel_studio" / "remote" / "local.py"

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
OBJECT_ID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
AUTHOR_LINE = re.compile(r"^(?P<name>.*) <(?P<email>.*)> (?P<stamp>\d+) [+-]\d{4}$")

#: deterministic author/comitter identity for every fixture commit
_IDENTITY = {
    "GIT_AUTHOR_NAME": "Alice Example",
    "GIT_AUTHOR_EMAIL": "alice@example.invalid",
    "GIT_COMMITTER_NAME": "Alice Example",
    "GIT_COMMITTER_EMAIL": "alice@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}

#: the five commits of the normal fixture, oldest first (message, author date)
COMMIT_PLAN = (
    ("Initial commit", "2026-11-01T00:00:00Z"),
    ("Update app one", "2026-11-02T00:00:00Z"),
    ("Update app two\n\nwith a body paragraph", "2026-11-03T00:00:00Z"),
    ("Update app three", "2026-11-04T00:00:00Z"),
    ("Add submodule entry", "2026-11-05T00:00:00Z"),
)

#: README fixture: raw marker-shaped text and a fenced block must survive byte for byte (D14).
README_TEXT = (
    "# proj\n"
    "\n"
    "A fixture repository.\n"
    "\n"
    "```text\n"
    "not a marker: <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>\n"
    "```\n"
)

#: binary fixture: a real NUL byte (git and the adapter both treat it as binary)
BINARY_BYTES = b"\x00\x01\x02binary payload"

#: a file that is text to a human but not valid UTF-8 (latin-1)
LATIN1_BYTES = b"caf\xe9 latin-1\n"

#: every write operation: name → callable (each must be `forbidden` locally)
WRITE_CALLS: dict[str, Callable[[LocalGitAdapter], object]] = {
    "post_comment": lambda adapter: adapter.post_comment(
        1, "hello", MarkerEnvelope(marker="<postel-b-x>")
    ),
    "create_pull_request": lambda adapter: adapter.create_pull_request(
        CreatePullRequestInput(head="main", base="main", title="t", body="b")
    ),
    "submit_review": lambda adapter: adapter.submit_review(
        1, ReviewSubmission(event=ReviewEvent.COMMENT, body="note")
    ),
}


def _git(*args: str, cwd: Path, when: str | None = None) -> str:
    """Run the real git CLI as fixture scaffolding (identity and dates pinned)."""
    env = dict(os.environ)
    env.update(_IDENTITY)
    if when is not None:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    result = subprocess.run(
        [REAL_GIT or "git", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout


def _init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", cwd=path)
    return path


def _tree_rows(root: Path) -> list[tuple[str, str, str, str]]:
    """Ground truth rows ``(path, mode, type, sha)`` from ``git ls-tree -r -t -l -z``."""
    raw = _git("ls-tree", "-r", "-t", "-l", "-z", "HEAD", cwd=root)
    rows: list[tuple[str, str, str, str]] = []
    for record in raw.split("\x00"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        mode, kind, sha, _size = meta.split()
        rows.append((path, mode, kind, sha))
    return rows


def _tree_sizes(root: Path) -> dict[str, str]:
    """Ground truth size column per path (``-`` for trees / gitlinks)."""
    raw = _git("ls-tree", "-r", "-t", "-l", "-z", "HEAD", cwd=root)
    sizes: dict[str, str] = {}
    for record in raw.split("\x00"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        sizes[path] = meta.split()[3]
    return sizes


def _cli_refs(root: Path) -> tuple[tuple[str, str, RefKind], ...]:
    """Ground truth ``(name, commit sha, kind)``: branches then tags, annotated tags peeled."""
    branches = _git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads", cwd=root)
    tags = _git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/tags", cwd=root)
    refs: list[tuple[str, str, RefKind]] = []
    for name in sorted(branches.split()):
        refs.append(
            (name, _git("rev-parse", f"refs/heads/{name}", cwd=root).strip(), RefKind.BRANCH)
        )
    for name in sorted(tags.split()):
        kind = _git("cat-file", "-t", f"refs/tags/{name}", cwd=root).strip()
        if kind == "tag":
            # annotated tag: `Ref.sha` is the commit it resolves to
            sha = _git("rev-parse", f"refs/tags/{name}^{{commit}}", cwd=root).strip()
        elif kind == "commit":
            # lightweight tag pointing straight at a commit
            sha = _git("rev-parse", f"refs/tags/{name}", cwd=root).strip()
        else:
            continue  # a tag pointing at a non-commit has no PRP Ref shape (skipped by the adapter)
        refs.append((name, sha, RefKind.TAG))
    return tuple(refs)


def _cli_commit_object(root: Path, sha: str) -> tuple[tuple[str, ...], str, str, str, str]:
    """Ground truth ``(parents, author name, author email, author timestamp, raw body)``."""
    raw = subprocess.run(
        [REAL_GIT or "git", "cat-file", "commit", sha],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert raw.returncode == 0, raw.stderr
    header, _, body = raw.stdout.partition("\n\n")
    parents: list[str] = []
    name = email = timestamp = ""
    for line in header.splitlines():
        if line.startswith("parent "):
            parents.append(line.removeprefix("parent "))
        elif line.startswith("author "):
            match = AUTHOR_LINE.match(line.removeprefix("author "))
            assert match is not None, line
            name, email, timestamp = match.group("name"), match.group("email"), match.group("stamp")
    assert timestamp, header
    return tuple(parents), name, email, timestamp, body


def _cli_blob_text(root: Path, path: str) -> str:
    """Ground truth: the blob bytes at HEAD, decoded as UTF-8."""
    raw = subprocess.run(
        [REAL_GIT or "git", "cat-file", "blob", f"HEAD:{path}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    assert raw.returncode == 0, raw.stderr
    return raw.stdout.decode("utf-8")


def _iso_from_unix(timestamp: str) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(int(timestamp), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FixtureRepo:
    """The normal boundary-matrix repository plus the facts the tests compare against."""

    root: Path
    commits: tuple[str, ...]  # newest first, as `git rev-list` reports them

    @property
    def head(self) -> str:
        return self.commits[0]


@pytest.fixture
def repo(tmp_path: Path) -> FixtureRepo:
    """The normal repository: five commits, branches, both tag kinds, binary, unicode, gitlink."""
    root = _init(tmp_path / "proj")
    (root / "README.md").write_text(README_TEXT, encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "guide.md").write_text("# guide\n\nHow to use it.\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "bin.dat").write_bytes(BINARY_BYTES)
    (root / "latin1.txt").write_bytes(LATIN1_BYTES)
    (root / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    (root / "文档-中文.md").write_text("中文内容\n", encoding="utf-8")
    (root / "link.txt").symlink_to("README.md")
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", COMMIT_PLAN[0][0], cwd=root, when=COMMIT_PLAN[0][1])

    for index, (message, when) in enumerate(COMMIT_PLAN[1:4], start=1):
        (root / "src" / "app.py").write_text(f"print('hello {index}')\n", encoding="utf-8")
        _git("add", "-A", cwd=root)
        _git("commit", "-qm", message, cwd=root, when=when)

    # A real gitlink entry (mode 160000) without checking out a submodule: a submodule entry is a
    # commit entry in the tree, which is exactly the boundary `get_tree`/`get_file` must respect.
    # It must be staged **after** the last `git add -A` (that would stage its deletion).
    head = _git("rev-parse", "HEAD", cwd=root).strip()
    _git("update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib", cwd=root)
    _git("commit", "-qm", COMMIT_PLAN[4][0], cwd=root, when=COMMIT_PLAN[4][1])

    _git("branch", "feature/x", "main~2", cwd=root)
    _git("tag", "v1.0", "main~2", cwd=root)
    _git("tag", "-a", "v2.0", "-m", "release two", "main~1", cwd=root)
    # a tag that points at a blob: PRP's `Ref.sha` is a commit, so `list_refs` skips it (D9)
    blob = subprocess.run(
        [REAL_GIT or "git", "hash-object", "-w", "--stdin"],
        cwd=root,
        input=BINARY_BYTES,
        capture_output=True,
        check=False,
    )
    assert blob.returncode == 0
    _git("tag", "blob-tag", blob.stdout.decode().strip(), cwd=root)

    rev_list = _git("rev-list", "HEAD", cwd=root).split()
    assert len(rev_list) == len(COMMIT_PLAN)
    return FixtureRepo(root=root, commits=tuple(rev_list))


@pytest.fixture
def adapter(repo: FixtureRepo) -> LocalGitAdapter:
    """A fresh adapter with a page size of two (so pagination is actually exercised)."""
    return LocalGitAdapter(repo.root, page_size=2)


@pytest.fixture
def empty_repo(tmp_path: Path) -> Path:
    """A real repository with **no commits** (git init only)."""
    return _init(tmp_path / "empty")


@pytest.fixture
def bare_repo(repo: FixtureRepo, tmp_path: Path) -> Path:
    """A bare clone: every read surface must still work (D15)."""
    target = tmp_path / "proj.git"
    subprocess.run(
        [REAL_GIT or "git", "clone", "-q", "--bare", str(repo.root), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (target / "HEAD").is_file()
    return target


@pytest.fixture
def detached_repo(repo: FixtureRepo, tmp_path: Path) -> Path:
    """A clone whose HEAD is detached at the fixture head (no default branch, D3)."""
    target = tmp_path / "detached"
    subprocess.run(
        [REAL_GIT or "git", "clone", "-q", str(repo.root), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    _git("checkout", "-q", "--detach", "HEAD", cwd=target)
    return target


# ---------------------------------------------------------------------------
# acceptance 2: get_repo / name / default branch / head sha
# ---------------------------------------------------------------------------


def test_get_repo_for_a_normal_worktree(repo: FixtureRepo, adapter: LocalGitAdapter) -> None:
    """验收 2: name + default branch + head sha, each compared to the git CLI."""
    binding = adapter.get_repo()
    assert binding.name == "proj"
    assert binding.owner == "local"
    assert binding.default_branch == "main"
    assert binding.private is True
    assert binding.capabilities == READ_ONLY_CAPABILITIES
    assert re.fullmatch(r"local:[0-9a-f]{16}", binding.id) is not None
    # RepoRef has no head field (17 §2). The head commit is the sha of the default-branch Ref.
    main = next(ref for ref in adapter.list_refs() if ref.name == binding.default_branch)
    assert main.sha == repo.head
    assert main.sha == _git("rev-parse", "HEAD", cwd=repo.root).strip()


def test_repo_id_is_stable_and_does_not_echo_the_absolute_path(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D2: the identity is a path hash — stable across instances, never the path itself."""
    again = LocalGitAdapter(repo.root)
    assert again.get_repo().id == adapter.get_repo().id
    assert str(repo.root) not in adapter.get_repo().id
    expected = hashlib.sha256(str(repo.root.resolve()).encode()).hexdigest()[:16]
    assert adapter.get_repo().id == f"local:{expected}"


def test_get_repo_of_an_empty_repository(empty_repo: Path) -> None:
    """Boundary: a repository with zero commits still reports its default branch (D3/D4)."""
    adapter = LocalGitAdapter(empty_repo)
    binding = adapter.get_repo()
    assert binding.name == "empty"
    assert binding.default_branch == "main"
    assert binding.capabilities == READ_ONLY_CAPABILITIES
    with pytest.raises(RemoteError) as caught:
        adapter.get_tree("main")
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


def test_get_repo_of_a_detached_head(detached_repo: Path) -> None:
    """D3: detached HEAD → the literal rev ``HEAD``, and that rev addresses the tree."""
    adapter = LocalGitAdapter(detached_repo)
    binding = adapter.get_repo()
    assert binding.default_branch == "HEAD"
    assert all(ref.name != "HEAD" for ref in adapter.list_refs())
    head_sha = _git("rev-parse", "HEAD", cwd=detached_repo).strip()
    assert adapter.get_tree("HEAD") == adapter.get_tree(head_sha)


def test_get_repo_of_a_bare_repository(bare_repo: Path, repo: FixtureRepo) -> None:
    """D15: a bare repository is supported — every read surface works without a worktree."""
    adapter = LocalGitAdapter(bare_repo)
    binding = adapter.get_repo()
    assert binding.name == "proj.git"
    assert binding.default_branch == "main"
    assert len(adapter.list_refs()) == len(_cli_refs(repo.root))
    assert [entry.path for entry in adapter.get_tree("main")] == [
        row[0] for row in _tree_rows(repo.root)
    ]
    assert adapter.get_readme("main").path == "README.md"
    assert adapter.list_commits("main").items[0].sha == repo.head


def test_subdirectory_input_resolves_to_the_worktree_root(repo: FixtureRepo) -> None:
    """D4: git discover semantics — a subdirectory resolves to its worktree root (documented)."""
    from_subdir = LocalGitAdapter(repo.root / "src")
    from_root = LocalGitAdapter(repo.root)
    assert from_subdir.get_repo().id == from_root.get_repo().id
    assert from_subdir.get_repo().name == "proj"
    assert from_subdir.get_tree("main") == from_root.get_tree("main")


def test_linked_worktree_input_resolves_to_that_worktree(repo: FixtureRepo, tmp_path: Path) -> None:
    """D4: a linked worktree is a work tree in its own right (``.git`` is a file there)."""
    target = tmp_path / "linked"
    _git("worktree", "add", "-q", str(target), "-b", "linked-branch", "main", cwd=repo.root)
    adapter = LocalGitAdapter(target)
    assert adapter.get_repo().name == "linked"
    assert adapter.get_repo().default_branch == "linked-branch"
    assert adapter.get_readme("main").path == "README.md"


@pytest.mark.parametrize("case", ["plain-directory", "file-path", "dot-git-directory", "missing"])
def test_construction_of_a_non_repository_raises_not_found(
    repo: FixtureRepo, tmp_path: Path, case: str
) -> None:
    """D4/D12: anything that is not a local repository is ``not_found``, with no path leaked."""
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "file.txt").write_text("x", encoding="utf-8")
    target = {
        "plain-directory": plain,
        "file-path": plain / "file.txt",
        "dot-git-directory": repo.root / ".git",
        "missing": tmp_path / "no-such-repo",
    }[case]
    with pytest.raises(RemoteError) as caught:
        LocalGitAdapter(target)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND
    assert str(tmp_path) not in caught.value.message


def test_page_size_must_be_positive(repo: FixtureRepo) -> None:
    """A bad page size is a programmer error (ValueError), exactly like the fake adapter."""
    with pytest.raises(ValueError, match="page_size"):
        LocalGitAdapter(repo.root, page_size=0)


# ---------------------------------------------------------------------------
# acceptance 3: list_refs (ground truth: for-each-ref)
# ---------------------------------------------------------------------------


def test_list_refs_matches_git_for_each_ref(repo: FixtureRepo, adapter: LocalGitAdapter) -> None:
    """D9: branches then tags sorted by name; annotated tags peeled to their commit."""
    refs = adapter.list_refs()
    assert [(ref.name, ref.sha, ref.kind) for ref in refs] == list(_cli_refs(repo.root))
    assert [ref.name for ref in refs] == ["feature/x", "main", "v1.0", "v2.0"]
    assert [ref.kind for ref in refs] == [
        RefKind.BRANCH,
        RefKind.BRANCH,
        RefKind.TAG,
        RefKind.TAG,
    ]
    annotated = next(ref for ref in refs if ref.name == "v2.0")
    assert annotated.sha == _git("rev-parse", "v2.0^{commit}", cwd=repo.root).strip()
    assert annotated.sha != _git("rev-parse", "refs/tags/v2.0", cwd=repo.root).strip()


def test_list_refs_skips_tags_that_do_not_point_at_commits(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D9: a tag pointing at a blob is not a commit ref; it is skipped, never misreported."""
    assert "blob-tag" in _git("tag", "--list", cwd=repo.root).split()
    assert all(ref.name != "blob-tag" for ref in adapter.list_refs())
    assert all(OBJECT_ID.fullmatch(ref.sha) for ref in adapter.list_refs())


def test_list_refs_on_an_empty_repository(empty_repo: Path) -> None:
    """0 branches + 0 tags is a successful empty answer, not an error."""
    assert LocalGitAdapter(empty_repo).list_refs() == ()


# ---------------------------------------------------------------------------
# acceptance 3: get_tree (ground truth: ls-tree)
# ---------------------------------------------------------------------------


def test_get_tree_is_flat_recursive_and_matches_git_ls_tree(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D7: ``-r -t`` is the ground truth; directories are entries, sizes are None for non-blobs."""
    tree = adapter.get_tree("main")
    assert [(entry.path, entry.mode, entry.type.value, entry.sha) for entry in tree] == _tree_rows(
        repo.root
    )
    by_path = {entry.path: entry for entry in tree}
    sizes = _tree_sizes(repo.root)
    assert by_path["docs"].type is TreeEntryType.TREE
    assert by_path["docs"].size is None
    assert sizes["docs"] == "-"
    assert by_path["docs"].mode == "040000"
    assert by_path["README.md"].type is TreeEntryType.BLOB
    assert by_path["README.md"].size == len(README_TEXT.encode())
    assert by_path["README.md"].size == int(sizes["README.md"])
    # unicode path comes back exactly as git stores it (`-z`, no quotePath escaping)
    assert "文档-中文.md" in by_path
    # symlink blob and submodule (gitlink) commit entry
    assert by_path["link.txt"].mode == "120000"
    assert by_path["vendor/lib"].mode == "160000"
    assert by_path["vendor/lib"].type is TreeEntryType.COMMIT
    assert by_path["vendor/lib"].size is None


@pytest.mark.parametrize("ref_kind", ["branch", "sha", "tag", "head"])
def test_get_tree_accepts_every_documented_ref_form(
    repo: FixtureRepo, adapter: LocalGitAdapter, ref_kind: str
) -> None:
    """D5: branch name, object id, tag name and HEAD all address the expected tree."""
    ref = {"branch": "main", "sha": repo.head, "tag": "v2.0", "head": "HEAD"}[ref_kind]
    expected_ref = "main~1" if ref_kind == "tag" else "HEAD"
    expected_sha = _git("rev-parse", f"{expected_ref}^{{tree}}", cwd=repo.root).strip()
    expected = _git("ls-tree", "-r", "-t", "-l", "-z", expected_sha, cwd=repo.root)
    assert [entry.path for entry in adapter.get_tree(ref)] == [
        record.partition("\t")[2] for record in expected.split("\x00") if record
    ]


def test_get_tree_missing_ref_is_not_found(adapter: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter.get_tree("no-such-ref")
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@pytest.mark.parametrize("ref", ["main~1", "HEAD^", "HEAD@{1}", "refs/heads/main:README.md", ""])
def test_rev_expression_refs_are_refused(adapter: LocalGitAdapter, ref: str) -> None:
    """🔄 D5: PRP ``ref`` is a ref, not a rev-expression language; refusal is ``not_found``."""
    with pytest.raises(RemoteError) as caught:
        adapter.get_tree(ref)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


def test_get_tree_of_a_non_commit_object_is_not_found(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """A tree id is a valid object id but not a commit; PRP refs address commits."""
    tree_sha = _git("rev-parse", "main^{tree}", cwd=repo.root).strip()
    with pytest.raises(RemoteError) as caught:
        adapter.get_tree(tree_sha)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


# ---------------------------------------------------------------------------
# acceptance 3: get_file (ground truth: cat-file blob)
# ---------------------------------------------------------------------------


def test_get_file_returns_blob_text(repo: FixtureRepo, adapter: LocalGitAdapter) -> None:
    content = adapter.get_file("main", "README.md")
    assert isinstance(content, FileContent)
    assert content.path == "README.md"
    assert content.text == README_TEXT
    assert content.text == _cli_blob_text(repo.root, "README.md")
    assert adapter.get_file("main", "文档-中文.md").text == "中文内容\n"
    assert adapter.get_file("v2.0", "README.md").text == _cli_blob_text(repo.root, "README.md")


def test_get_file_is_raw_and_not_normalised(adapter: LocalGitAdapter) -> None:
    """D8/D14: blob bytes verbatim — CRLF survives, no filter/smudge step is applied."""
    assert adapter.get_file("main", "crlf.txt").text == "one\r\ntwo\r\n"


def test_get_file_of_a_symlink_returns_the_link_target(adapter: LocalGitAdapter) -> None:
    """A symlink is a blob whose content is the target path — that is git's ground truth."""
    assert adapter.get_file("main", "link.txt").text == "README.md"


def test_get_file_missing_path_is_not_found(adapter: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter.get_file("main", "no-such-file.txt")
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@pytest.mark.parametrize("path", ["docs", "vendor/lib"])
def test_get_file_non_blob_paths_are_not_found(adapter: LocalGitAdapter, path: str) -> None:
    """A directory or a submodule entry is not a file in PRP."""
    with pytest.raises(RemoteError) as caught:
        adapter.get_file("main", path)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@pytest.mark.parametrize(
    "path",
    ["./README.md", "../README.md", "docs/../README.md", "/README.md", "README.md/", "a//b", ""],
)
def test_unusual_path_arguments_are_refused(adapter: LocalGitAdapter, path: str) -> None:
    """🔄 D6: repository-relative paths only; ``./README.md`` would otherwise resolve in git."""
    with pytest.raises(RemoteError) as caught:
        adapter.get_file("main", path)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND
    assert caught.value.message == "path is not a repository-relative path"


def test_get_file_binary_is_platform(adapter: LocalGitAdapter) -> None:
    """D8: binary content is refused explicitly (``platform``), never lossy-decoded."""
    with pytest.raises(RemoteError) as caught:
        adapter.get_file("main", "bin.dat")
    assert caught.value.kind is RemoteErrorKind.PLATFORM
    assert "binary" in caught.value.message


def test_get_file_non_utf8_text_is_platform(adapter: LocalGitAdapter) -> None:
    """D8: invalid UTF-8 is not text either — mojibake would corrupt data silently."""
    with pytest.raises(RemoteError) as caught:
        adapter.get_file("main", "latin1.txt")
    assert caught.value.kind is RemoteErrorKind.PLATFORM
    assert "UTF-8" in caught.value.message


def test_get_file_oversized_text_is_platform(
    adapter: LocalGitAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: the size cap is checked before the content is read (memory bound)."""
    monkeypatch.setattr(local_mod, "MAX_FILE_BYTES", 4)
    with pytest.raises(RemoteError) as caught:
        adapter.get_file("main", "README.md")
    assert caught.value.kind is RemoteErrorKind.PLATFORM
    assert "text limit" in caught.value.message


# ---------------------------------------------------------------------------
# acceptance 3: get_readme (documented filename order)
# ---------------------------------------------------------------------------


def test_get_readme_returns_the_root_readme_and_raw_text(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D14: raw Markdown — marker-shaped text and fences survive byte for byte."""
    readme = adapter.get_readme("main")
    assert readme.path == "README.md"
    assert readme.text == README_TEXT
    assert readme.text == _cli_blob_text(repo.root, "README.md")
    assert "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>" in readme.text


@pytest.mark.parametrize(
    ("present", "winner"),
    [
        (("README", "README.md"), "README"),
        (("README.md", "readme.txt"), "README.md"),
        (("README.rst",), "README.rst"),
        (("README.txt", "README.adoc"), "README.txt"),
        (("readme.md", "README.md"), "README.md"),
        (("readme",), "readme"),
    ],
)
def test_get_readme_finds_root_readme_in_documented_order(
    tmp_path: Path, present: tuple[str, ...], winner: str
) -> None:
    """D8: the first present candidate in the documented order wins."""
    root = _init(tmp_path / "readme-repo")
    (root / "main.txt").write_text("x\n", encoding="utf-8")
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", "seed", cwd=root)
    for name in present:
        (root / name).write_text(f"# {name}\n", encoding="utf-8")
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", "readme candidates", cwd=root)
    readme = LocalGitAdapter(root).get_readme("main")
    assert readme.path == winner
    assert readme.text == f"# {winner}\n"


def test_get_readme_missing_is_not_found(tmp_path: Path) -> None:
    """No root README → not_found; a ``docs/README.md`` is not a root README."""
    root = _init(tmp_path / "no-readme")
    (root / "main.txt").write_text("x\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "README.md").write_text("# nested\n", encoding="utf-8")
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", "seed", cwd=root)
    with pytest.raises(RemoteError) as caught:
        LocalGitAdapter(root).get_readme("main")
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


# ---------------------------------------------------------------------------
# acceptance 4: list_commits (ground truth: rev-list / commit objects)
# ---------------------------------------------------------------------------


def test_list_commits_matches_git_rev_list_order(repo: FixtureRepo) -> None:
    """D10: one big page is exactly ``git rev-list`` order (newest first)."""
    page = LocalGitAdapter(repo.root, page_size=50).list_commits("main")
    assert tuple(commit.sha for commit in page.items) == repo.commits
    assert page.next_cursor is None


def test_list_commits_pagination_visits_each_commit_once(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D10: full traversal at page_size=2 neither repeats nor drops a commit."""
    collected: list[str] = []
    page = adapter.list_commits("main")
    assert len(page.items) == 2
    assert page.next_cursor is not None
    collected.extend(commit.sha for commit in page.items)
    while page.next_cursor is not None:
        page = adapter.list_commits("main", page.next_cursor)
        collected.extend(commit.sha for commit in page.items)
    assert tuple(collected) == repo.commits
    assert len(collected) == len(set(collected))


def test_list_commits_fields_match_the_commit_object(repo: FixtureRepo) -> None:
    """D10: parents / author / date / message come from the commit object, normalised per D4."""
    commits = LocalGitAdapter(repo.root, page_size=50).list_commits("main").items
    assert len(commits) == len(COMMIT_PLAN)
    for commit in commits:
        parents, name, email, timestamp, body = _cli_commit_object(repo.root, commit.sha)
        assert commit.parents == parents
        assert commit.author.platform_id == email
        assert commit.author.login == email.split("@", 1)[0]
        assert commit.author.display_name == name
        assert commit.date == _iso_from_unix(timestamp)
        assert ISO_UTC.fullmatch(commit.date) is not None
        expected_message = body[:-1] if body.endswith("\n") else body
        assert commit.message == expected_message
    assert commits[2].message == "Update app two\n\nwith a body paragraph"


def test_list_commits_last_page_and_page_larger_than_history(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """Page boundaries: last page has no cursor; a page bigger than history is one last page."""
    pages = 0
    page = adapter.list_commits("main")
    while page.next_cursor is not None:
        pages += 1
        page = adapter.list_commits("main", page.next_cursor)
    assert pages == 2  # 5 commits at 2 per page: 2 + 2 + 1
    assert len(page.items) == 1
    assert page.next_cursor is None
    single = LocalGitAdapter(repo.root, page_size=50).list_commits("main")
    assert single.next_cursor is None
    assert len(single.items) == len(COMMIT_PLAN)


def test_list_commits_past_the_end_is_an_empty_last_page(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """Following a cursor past the end returns an empty last page, not an error (G01 D8)."""
    query = query_fingerprint("list_commits", ref=repo.head)
    page = adapter.list_commits("main", encode_cursor(query, 99))
    assert page == Page(items=(), next_cursor=None)


def test_list_commits_foreign_cursor_is_conflict(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D10/G01 D8: a cursor is bound to the query — a different ref is a restart signal."""
    del repo
    cursor = adapter.list_commits("main").next_cursor
    assert cursor is not None
    with pytest.raises(RemoteError) as caught:
        adapter.list_commits("feature/x", cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT
    with pytest.raises(RemoteError) as caught:
        adapter.list_issues(page=cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_list_commits_malformed_cursor_is_conflict(adapter: LocalGitAdapter) -> None:
    with pytest.raises(RemoteError) as caught:
        adapter.list_commits("main", "not-a-cursor")
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_list_commits_moved_ref_between_pages_is_conflict(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """D10: the cursor is bound to the resolved commit, so a moved ref restarts the client."""
    first = adapter.list_commits("main")
    assert first.next_cursor is not None
    (repo.root / "moved.txt").write_text("x\n", encoding="utf-8")
    _git("add", "-A", cwd=repo.root)
    _git("commit", "-qm", "moved after page one", cwd=repo.root, when="2026-11-06T00:00:00Z")
    with pytest.raises(RemoteError) as caught:
        adapter.list_commits("main", first.next_cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_list_commits_on_a_tag_and_a_sha(repo: FixtureRepo, adapter: LocalGitAdapter) -> None:
    """D5/D10: a tag and its commit id address the same history."""
    from_tag = adapter.list_commits("v2.0")
    from_sha = adapter.list_commits(_git("rev-parse", "v2.0^{commit}", cwd=repo.root).strip())
    assert from_tag == from_sha
    assert from_tag.items[0].sha == _git("rev-parse", "v2.0^{commit}", cwd=repo.root).strip()


@pytest.mark.parametrize("ref", ["main", "HEAD"])
def test_list_commits_missing_ref_and_empty_repository(empty_repo: Path, ref: str) -> None:
    """An unborn branch has no commits: ``not_found``, not an empty page."""
    with pytest.raises(RemoteError) as caught:
        LocalGitAdapter(empty_repo).list_commits(ref)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


# ---------------------------------------------------------------------------
# acceptance 5: capability honesty — no fake data, no silent success
# ---------------------------------------------------------------------------


def test_capabilities_are_read_only(adapter: LocalGitAdapter) -> None:
    """D11: local repositories advertise ``read`` only — the UI can hide write surfaces."""
    assert adapter.capabilities() == READ_ONLY_CAPABILITIES
    assert adapter.get_repo().capabilities == READ_ONLY_CAPABILITIES
    assert adapter.capabilities() == frozenset({"read"})


@pytest.mark.parametrize("op", list(WRITE_CALLS))
def test_write_ops_are_forbidden_with_permission_denied(adapter: LocalGitAdapter, op: str) -> None:
    """🔄 验收 5: every write is the normalised ``forbidden`` (PERMISSION_DENIED), never success."""
    with pytest.raises(RemoteError) as caught:
        WRITE_CALLS[op](adapter)
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert caught.value.app_code == "PERMISSION_DENIED"
    assert caught.value.op == op


def test_write_ops_are_refused_before_any_argument_is_used(adapter: LocalGitAdapter) -> None:
    """D11/D12: capability gating is the first thing every write does (no partial work)."""
    with pytest.raises(RemoteError) as caught:
        adapter.create_pull_request(
            CreatePullRequestInput(head="nope", base="nope", title="", body="")
        )
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN


def test_pull_requests_and_issues_are_empty_pages(adapter: LocalGitAdapter) -> None:
    """D11: a local repository has zero PRs/issues — empty pages, no fake data."""
    assert adapter.list_pull_requests() == Page.empty()
    assert adapter.list_issues() == Page.empty()


@pytest.mark.parametrize("call", ["get_pull_request", "get_issue", "list_comments", "list_reviews"])
def test_missing_remote_objects_are_not_found(adapter: LocalGitAdapter, call: str) -> None:
    """D11: by-number reads of platform objects do not exist locally."""
    with pytest.raises(RemoteError) as caught:
        if call == "get_pull_request":
            adapter.get_pull_request(1)
        elif call == "get_issue":
            adapter.get_issue(1)
        elif call == "list_comments":
            adapter.list_comments(1)
        else:
            adapter.list_reviews(1)
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND
    assert caught.value.op == call


# ---------------------------------------------------------------------------
# acceptance 6: no network, no writes, hardened environment
# ---------------------------------------------------------------------------


def test_only_local_git_subcommands_are_allowed() -> None:
    """🔄 D13: the allowlist is exactly the read-only local set, disjoint from network commands."""
    assert (
        frozenset({"cat-file", "for-each-ref", "log", "ls-tree", "rev-parse", "symbolic-ref"})
        == local_mod._ALLOWED_SUBCOMMANDS
    )
    assert local_mod._ALLOWED_SUBCOMMANDS.isdisjoint(local_mod._NETWORK_SUBCOMMANDS)
    assert {"clone", "fetch", "pull", "push", "ls-remote"} <= local_mod._NETWORK_SUBCOMMANDS


def test_a_network_subcommand_is_refused_before_git_runs(tmp_path: Path) -> None:
    """D13: the runtime guard refuses anything outside the allowlist, whatever the caller does."""
    with pytest.raises(RemoteError) as caught:
        local_mod._run_git(["fetch", "origin"], root=tmp_path, op="probe")
    assert caught.value.kind is RemoteErrorKind.PLATFORM
    assert "allowlist" in caught.value.message


def test_every_read_operation_uses_an_allowed_subcommand(
    repo: FixtureRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D13: instrument the process boundary with a PATH shim that logs argv, then run every read."""
    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    log = tmp_path / "git-argv.log"
    shim = shim_dir / "git"
    shim.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n"
        f'exec {shlex.quote(REAL_GIT or "git")} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    adapter = LocalGitAdapter(repo.root, page_size=2)
    adapter.get_repo()
    adapter.list_refs()
    adapter.get_tree("main")
    adapter.get_file("main", "README.md")
    adapter.get_readme("main")
    adapter.list_commits("main")
    adapter.list_pull_requests()
    adapter.list_issues()
    with pytest.raises(RemoteError):
        adapter.get_pull_request(1)  # not_found is still a read

    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines, "the shim was never invoked — the adapter did not use git from PATH"
    subcommands = set()
    for line in lines:
        tokens = line.split()
        assert tokens and tokens[0] == "-C", f"unexpected git invocation shape: {line!r}"
        subcommands.add(tokens[2])
    assert subcommands <= local_mod._ALLOWED_SUBCOMMANDS, subcommands
    assert {"rev-parse", "ls-tree", "cat-file", "log", "for-each-ref"} <= subcommands


def test_reads_leave_the_repository_untouched(repo: FixtureRepo) -> None:
    """D13/D16: the whole read surface is side-effect free (status / refs / HEAD unchanged)."""
    adapter = LocalGitAdapter(repo.root, page_size=2)

    def snapshot() -> tuple[str, str, str]:
        return (
            _git("status", "--porcelain", cwd=repo.root),
            _git("for-each-ref", cwd=repo.root),
            _git("rev-parse", "HEAD", cwd=repo.root),
        )

    before = snapshot()
    adapter.get_repo()
    adapter.list_refs()
    adapter.get_tree("main")
    adapter.get_file("main", "README.md")
    adapter.get_readme("main")
    adapter.list_commits("main")
    adapter.list_pull_requests()
    adapter.list_issues()
    with pytest.raises(RemoteError):
        adapter.get_tree("no-such-ref")
    with pytest.raises(RemoteError):
        adapter.list_commits("main", "garbage")
    assert snapshot() == before


def test_git_environment_is_hardened(monkeypatch: pytest.MonkeyPatch) -> None:
    """🔄 D13: no inherited repo overrides, no terminal prompt, no system config."""
    inherited = (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
    )
    for name in inherited:
        monkeypatch.setenv(name, "/tmp/elsewhere")
    env = local_mod._environment()
    for name in inherited:
        assert name not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    # drift guard: the kernel's git layer (gitops) uses the same hard constraints (G06 D1)
    shared = gitops.git_env()
    for key in ("GIT_TERMINAL_PROMPT", "GIT_CONFIG_NOSYSTEM", "GIT_OPTIONAL_LOCKS"):
        assert env[key] == shared[key]


def test_source_imports_are_local_only() -> None:
    """D1: the adapter imports stdlib + remote only; no network module may be reachable."""
    tree = ast.parse(LOCAL_SOURCE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    network = {"aiohttp", "asyncio", "http", "httpx", "requests", "socket", "ssl", "urllib"}
    roots = {name.split(".")[0] for name in imported}
    assert not (roots & network), roots & network
    internal = {name for name in imported if name.startswith("postel_studio")}
    for name in internal:
        assert name == "postel_studio.remote" or name.startswith("postel_studio.remote."), name
    # and the six other files stay IO-free (G01 D13); only this one file has the exception
    for path in sorted(LOCAL_SOURCE.parent.glob("*.py")):
        if path == LOCAL_SOURCE:
            continue
        assert "subprocess" not in path.read_text(encoding="utf-8"), (
            f"{path.name} must stay IO-free"
        )


# ---------------------------------------------------------------------------
# acceptance 7: normalised errors, safe messages
# ---------------------------------------------------------------------------


def test_git_failure_maps_to_platform_without_leaking_paths(
    repo: FixtureRepo, adapter: LocalGitAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D12: a git that cannot start is ``platform``; the message has no path and no stderr text."""
    monkeypatch.setenv("PATH", "")
    for call in ("get_repo", "list_refs"):
        with pytest.raises(RemoteError) as caught:
            if call == "get_repo":
                adapter.get_repo()
            else:
                adapter.list_refs()
        assert caught.value.kind is RemoteErrorKind.PLATFORM, call
        assert str(repo.root) not in caught.value.message, call
        assert "fatal" not in caught.value.message.lower(), call


def test_deleted_repository_reads_are_not_found(tmp_path: Path) -> None:
    """D12: a repository that vanished after construction fails ``not_found`` safely."""
    root = _init(tmp_path / "ephemeral")
    (root / "README.md").write_text("x\n", encoding="utf-8")
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", "seed", cwd=root)
    adapter = LocalGitAdapter(root)
    shutil.rmtree(root)
    for call in ("get_repo", "list_refs", "get_tree", "get_file", "get_readme", "list_commits"):
        with pytest.raises(RemoteError) as caught:
            if call in ("get_repo", "list_refs"):
                getattr(adapter, call)()
            elif call in ("get_tree", "get_readme", "list_commits"):
                getattr(adapter, call)("HEAD")
            else:
                adapter.get_file("HEAD", "README.md")
        assert caught.value.kind is RemoteErrorKind.NOT_FOUND, call
        assert str(tmp_path) not in caught.value.message, call
        assert "fatal" not in caught.value.message.lower(), call


def test_not_found_messages_do_not_contain_the_repository_root(
    repo: FixtureRepo, adapter: LocalGitAdapter
) -> None:
    """05 §4.2: object-level messages may name refs/paths, never the absolute repository path."""
    failures: tuple[Callable[[], object], ...] = (
        lambda: adapter.get_tree("no-such-ref"),
        lambda: adapter.get_file("main", "no-such-file"),
        lambda: adapter.get_file("main", "../escape"),
        lambda: adapter.list_commits("main", "garbage"),
        lambda: adapter.get_pull_request(7),
    )
    for failure in failures:
        with pytest.raises(RemoteError) as caught:
            failure()
        assert str(repo.root) not in caught.value.message
        assert str(repo.root) not in str(caught.value)


def test_every_error_is_a_normalised_remote_error(adapter: LocalGitAdapter) -> None:
    """D12: no raw OSError / UnicodeDecodeError / subprocess error ever escapes the adapter."""
    cases: tuple[Callable[[], object], ...] = (
        lambda: adapter.get_tree("no-such-ref"),
        lambda: adapter.get_tree("main~1"),
        lambda: adapter.get_file("main", "bin.dat"),
        lambda: adapter.get_file("main", "missing.txt"),
        lambda: adapter.list_commits("main", "garbage"),
        lambda: adapter.get_issue(3),
        lambda: adapter.post_comment(1, "x", MarkerEnvelope(marker="m")),
    )
    for case in cases:
        with pytest.raises(RemoteError) as caught:
            case()
        assert caught.value.kind in set(RemoteErrorKind)
