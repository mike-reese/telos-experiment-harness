"""The one caller of `git` on a registered checkout.

The inventory holds no commit. Git is the record of the commits: this module reads them when a
page renders or a request resolves a ref, and takes the tree of one commit for a build. Nothing
here caches. `provenance.git_info` reads the harness's own checkout for the run's identity and
stays where it is.
"""

from __future__ import annotations

import io
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

COMMITS_LIMIT = 50


class CheckoutError(ValueError):
    """The checkout is not a git repository, or does not hold what was asked."""


@dataclass(frozen=True)
class Commit:
    hash: str
    subject: str
    committed_at: str
    refs: tuple[str, ...]


def _git(path: Path, *args: str, binary: bool = False) -> str | bytes:
    done = subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=not binary, timeout=120
    )
    if done.returncode != 0:
        error = done.stderr.decode(errors="replace") if binary else done.stderr
        raise CheckoutError(f"git {args[0]} failed in {path}: {error.strip()[:300]}")
    return done.stdout


def is_repository(path: str | Path) -> bool:
    """True when `path` is the root of a git repository's working tree."""
    root = Path(path).resolve()
    if not root.is_dir():
        return False
    try:
        top = _git(root, "rev-parse", "--show-toplevel").strip()
    except CheckoutError:
        return False
    return Path(top).resolve() == root


def resolve(path: str | Path, ref: str) -> str:
    """The full hash of the commit `ref` names in the checkout. A ref it does not hold is a
    `CheckoutError`."""
    try:
        return _git(Path(path), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    except CheckoutError as error:
        raise CheckoutError(f"the checkout {path} holds no commit {ref!r}") from error


def commits(
    path: str | Path, limit: int = COMMITS_LIMIT, branch: str | None = None
) -> list[Commit]:
    """The commits of every ref, or of one branch of `branches`, newest first, at most `limit`,
    with the refs that point at each."""
    if branch is not None and branch not in branches(path):
        raise CheckoutError(f"the checkout {path} holds no branch {branch!r}")
    out = _git(
        Path(path), "log", f"-n{limit}", "--date-order", "--format=%H%x1f%s%x1f%cI%x1f%D",
        *([branch, "--"] if branch is not None else ["--all"]),
    )  # fmt: skip
    found = []
    for line in out.splitlines():
        hash_, subject, committed_at, decoration = line.split("\x1f")
        refs = []
        for part in decoration.split(", ") if decoration else []:
            part = part.replace("HEAD -> ", "")
            if part.startswith("tag: "):
                part = part[len("tag: ") :]
            if part and part != "HEAD":
                refs.append(part)
        found.append(Commit(hash_, subject, committed_at, tuple(refs)))
    return found


def branches(path: str | Path) -> list[str]:
    """The local and remote-tracking branches of the checkout, newest commit first. A remote's
    symbolic `HEAD` is no branch and is left out."""
    out = _git(
        Path(path), "for-each-ref", "--sort=-committerdate",
        "--format=%(refname)%1f%(symref)%1f%(refname:short)", "refs/heads", "refs/remotes",
    )  # fmt: skip
    found = []
    for line in out.splitlines():
        _, symref, short = line.split("\x1f")
        if not symref:
            found.append(short)
    return found


def archive(path: str | Path, commit: str, into: str | Path) -> Path:
    """Extract the tree of `commit` into the directory `into`, never the working tree."""
    data = _git(Path(path), "archive", "--format=tar", commit, binary=True)
    target = Path(into)
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(target, filter="data")
    return target
