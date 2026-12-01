"""D07: the pure half of `repo.stats` — git output in, numbers out.

`gitops/repo.py` owns the child-process calls (05 §3.3: literal argv, no shell, a timeout), and this
module owns the arithmetic. Splitting it this way is what makes the numbers testable without a
repository: every function here takes the text a `git log`/`git ls-tree` produced and returns a
plain value, and nothing here can fail on a shell, a path or a clock.

Three rules that decide the shape of the answer (D07 spec §2 D2):

1. **The window is stated, never implied.** `repo.stats` reads at most
   :data:`postel_studio.domain.protocol.STATS_WINDOW_COMMITS` commits; every number derived from
   that walk (`contributors`, `activity`, `files`, `lastTouched`) describes the window, and the
   payload's `window` says how much of the history that was. The only global number is `commits`,
   which comes from `git rev-list --count` and is exact.
2. **Absence is absence.** A path not touched inside the window is *missing* from the
   `lastTouched` map; it is never mapped to the newest commit that happens to be there. Over the
   caps (`files` / `lastTouched` / `languages`) the payload carries an explicit truncation flag.
3. **Times are the commit's own dates.** `%aI` (author date, strict ISO-8601 with the author's
   offset) is what the activity chart buckets on — the same date `git log` shows a human, so the
   chart and the commit list cannot disagree about which week a commit belongs to.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

#: Extension → language name. Deliberately small and honest: it covers the languages a repository
#: at this stage of the product actually contains, and anything else lands in :data:`OTHER` rather
#: than being guessed from a filename. GitHub's own linguist has 700+ entries and a size model; a
#: wrong attribution is worse than `Other`.
LANGUAGES: Final[dict[str, str]] = {
    ".py": "Python",
    ".pyi": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".php": "PHP",
    ".c": "C",
    ".h": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".hpp": "C++",
    ".cs": "C#",
    ".swift": "Swift",
    ".m": "Objective-C",
    ".scala": "Scala",
    ".sh": "Shell",
    ".bash": "Shell",
    ".zsh": "Shell",
    ".ps1": "PowerShell",
    ".lua": "Lua",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".dart": "Dart",
    ".sql": "SQL",
    ".md": "Markdown",
    ".rst": "reStructuredText",
    ".html": "HTML",
    ".htm": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
}

#: The bucket for a tracked file whose extension this table does not know (and for a file with no
#: extension at all). It is a real answer — "we counted it, we cannot name its language".
OTHER: Final = "Other"

#: `git log`'s record/field separators (DOS: 0x01 file start, 0x00 record start, 0x1f field). They
#: are control characters on purpose: a commit message, an author name or a path can contain a
#: tab, a `|` or a NUL-free printable, but not these — so one `--format` can carry four fields and
#: its numstat body without ambiguity.
FIELD: Final = "\x1f"
RECORD: Final = "\x00"


@dataclass(frozen=True, slots=True)
class WalkCommit:
    """One commit of the bounded walk: who, when, and what it touched.

    ``files`` is ``(path, added, deleted)``; ``added``/``deleted`` are ``None`` for a binary touch
    (`git log --numstat` prints ``-``), which is exactly the information a chart must not turn
    into ``0`` silently.
    """

    sha: str
    at: str
    author: str
    email: str
    files: tuple[tuple[str, int | None, int | None], ...]


class StatsParseError(ValueError):
    """`git log`/`git ls-tree` produced something this parser does not understand.

    A parse failure is a *deployment* surprise (a git version whose output shape changed), not user
    data, so it is raised as an exception the caller maps to a registered code — never swallowed
    into a zero, which would make the page show "0 commits" for a repository full of them.
    """


def iso_date(text: str) -> str:
    """Validate and normalise one `%aI` value; an unparseable date is a parse error, not a guess.

    Normalising matters because git is not consistent across its own formats: `%aI` on a
    ``+0000`` commit prints ``…Z``, while `datetime.isoformat` prints ``…+00:00``. Two dates from
    the same repository must not differ by which command produced them, so every timestamp in the
    `repo.stats` payload goes through here.
    """
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError as exc:
        raise StatsParseError(f"commit date is not ISO-8601: {text!r}") from exc
    return moment.isoformat()


def _week_of(text: str) -> str:
    """The Monday of the week a `%aI` value falls in, as ``YYYY-MM-DD`` (the chart's bucket key)."""
    moment = datetime.fromisoformat(text.strip())
    monday = moment.date().toordinal() - moment.weekday()
    return datetime.fromordinal(monday).date().isoformat()


def parse_walk(text: str) -> tuple[WalkCommit, ...]:
    """Parse ``git log --format=… --numstat`` output into commits, in git order (newest first).

    Shape of one record (the format string lives in `gitops/repo.STATS_LOG_FORMAT`)::

        \\0<sha>\\x1f<author-date>\\x1f<author-name>\\x1f<author-email>
        <added>\\t<deleted>\\t<path>
        …

    The leading NUL is why the first split chunk is empty — that is the format, not a malformed
    record, and asserting it keeps the parser honest if the format string ever changes.
    """
    commits: list[WalkCommit] = []
    for chunk in text.split(RECORD):
        if not chunk.strip():
            continue
        head, _, body = chunk.partition("\n")
        fields = head.split(FIELD)
        if len(fields) != 4:
            raise StatsParseError(f"commit header has {len(fields)} fields, expected 4: {head!r}")
        sha, at, author, email = fields
        if not sha:
            raise StatsParseError("commit header has an empty sha")
        files: list[tuple[str, int | None, int | None]] = []
        for line in body.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                raise StatsParseError(f"numstat line has {len(parts)} fields: {line!r}")
            added, deleted, path = parts
            files.append((path, _int_or_none(added), _int_or_none(deleted)))
        commits.append(
            WalkCommit(sha=sha, at=iso_date(at), author=author, email=email, files=tuple(files))
        )
    return tuple(commits)


def _int_or_none(text: str) -> int | None:
    """`--numstat` prints ``-`` for a binary file; that is "unknown", not zero."""
    value = text.strip()
    if value == "-":
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise StatsParseError(f"numstat count is not an integer: {text!r}") from exc


def contributors(commits: tuple[WalkCommit, ...]) -> int:
    """Distinct author identities **in the walk** (email case-folded; git's own identity key)."""
    return len({commit.email.strip().casefold() for commit in commits if commit.email.strip()})


def activity(commits: tuple[WalkCommit, ...], *, max_weeks: int) -> tuple[dict[str, object], ...]:
    """Weekly commit counts, **oldest → newest**, at most ``max_weeks`` buckets.

    A week with no commit is *absent* rather than a zero row: the chart draws a bar per bucket and
    a missing bucket is a zero-height bar, while an explicit zero would have to be invented for
    every week the repository did not exist yet.
    """
    counts: dict[str, int] = {}
    for commit in commits:
        key = _week_of(commit.at)
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts.items())[-max_weeks:]
    return tuple({"week": week, "commits": count} for week, count in ordered)


def per_file(
    commits: tuple[WalkCommit, ...], *, max_files: int
) -> tuple[tuple[dict[str, object], ...], bool]:
    """Per-file change counts (``changes`` = touching commits), ordered by changes then path.

    Returns ``(rows, truncated)``; ``truncated`` is true when the walk touched more distinct paths
    than the cap, so the page can say "showing the 100 most-changed of N" instead of pretending.
    """
    changes: dict[str, int] = {}
    additions: dict[str, int] = {}
    deletions: dict[str, int] = {}
    for commit in commits:
        for path, added, deleted in commit.files:
            changes[path] = changes.get(path, 0) + 1
            if added is not None:
                additions[path] = additions.get(path, 0) + added
            if deleted is not None:
                deletions[path] = deletions.get(path, 0) + deleted
    ordered = sorted(changes.items(), key=lambda item: (-item[1], item[0]))
    rows = tuple(
        {
            "path": path,
            "changes": count,
            "insertions": additions.get(path, 0),
            "deletions": deletions.get(path, 0),
        }
        for path, count in ordered[:max_files]
    )
    return rows, len(ordered) > len(rows)


def last_touch(
    commits: tuple[WalkCommit, ...], *, max_paths: int
) -> tuple[dict[str, dict[str, object]], bool]:
    """Newest touch per path inside the walk: ``{path: {sha, author, at}}``.

    ``commits`` is newest-first (git's order), so the first time a path appears is its last touch.
    The map is capped at ``max_paths`` keys, kept in arrival order (newest first) — a path beyond
    the cap is omitted and ``truncated`` is true.
    """
    seen: dict[str, dict[str, object]] = {}
    truncated = False
    for commit in commits:
        for path, _added, _deleted in commit.files:
            if path in seen:
                continue
            if len(seen) >= max_paths:
                truncated = True
                continue
            seen[path] = {"sha": commit.sha[:8], "author": commit.author, "at": commit.at}
    return seen, truncated


def parse_tree_blobs(text: str) -> tuple[tuple[str, int], ...]:
    """Parse ``git ls-tree -r -l -z`` output into ``(path, size)`` for **blobs only**.

    Records are NUL-separated (``-z`` disables path quoting, so a non-ASCII path arrives verbatim);
    a record's metadata and path are separated by a tab. Submodules are `commit` entries with no
    size and are skipped — they are not this repository's bytes.
    """
    blobs: list[tuple[str, int]] = []
    for record in text.split("\x00"):
        if not record.strip():
            continue
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) != 4:
            raise StatsParseError(f"ls-tree record has {len(fields)} fields: {record!r}")
        _mode, kind, _sha, size = fields
        if kind != "blob":
            continue
        try:
            blobs.append((path, int(size)))
        except ValueError as exc:
            raise StatsParseError(f"ls-tree size is not an integer: {record!r}") from exc
    return tuple(blobs)


def languages(
    blobs: tuple[tuple[str, int], ...], *, max_languages: int
) -> tuple[tuple[dict[str, object], ...], bool]:
    """Group tracked files by language, ordered by bytes desc (``files`` is the file count)."""
    totals: dict[str, list[int]] = {}
    for path, size in blobs:
        name = LANGUAGES.get(_extension(path), OTHER)
        bucket = totals.setdefault(name, [0, 0])
        bucket[0] += 1
        bucket[1] += size
    ordered = sorted(totals.items(), key=lambda item: (-item[1][1], item[0]))
    rows = tuple(
        {"name": name, "files": counts[0], "bytes": counts[1]}
        for name, counts in ordered[:max_languages]
    )
    return rows, len(ordered) > len(rows)


def _extension(path: str) -> str:
    """Lower-cased extension including the dot; ``""`` when the file has none."""
    name = path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return "" if dot <= 0 else name[dot:].lower()


__all__ = [
    "FIELD",
    "LANGUAGES",
    "OTHER",
    "RECORD",
    "StatsParseError",
    "WalkCommit",
    "activity",
    "contributors",
    "iso_date",
    "languages",
    "last_touch",
    "parse_tree_blobs",
    "parse_walk",
    "per_file",
]
