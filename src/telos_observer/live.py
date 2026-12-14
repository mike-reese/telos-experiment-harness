"""Read the live files of one arm for the observer's run view."""

from datetime import datetime, timezone
from pathlib import Path

MAX_TREE_ENTRIES = 2000


def _modified(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def workspace_tree(workspace: Path) -> dict:
    """The current directory structure, with a clear bound for large workspaces."""
    entries = []
    if not workspace.is_dir():
        return {"entries": entries, "truncated": False}
    try:
        children = sorted(workspace.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return {"entries": entries, "truncated": False}
    pending = [(child, 0) for child in reversed(children)]
    while pending and len(entries) < MAX_TREE_ENTRIES:
        child, depth = pending.pop()
        try:
            kind = "link" if child.is_symlink() else "directory" if child.is_dir() else "file"
            entries.append({
                "path": child.relative_to(workspace).as_posix(),
                "name": child.name,
                "kind": kind,
                "depth": depth,
                "modified": _modified(child),
            })
            if kind == "directory":
                children = sorted(child.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
                pending.extend((entry, depth + 1) for entry in reversed(children))
        except OSError:
            continue
    return {"entries": entries, "truncated": bool(pending)}


def live_arm(artifact_root: str, stage: int, arm: str) -> dict:
    root = Path(artifact_root) / "stages" / f"{stage:03d}" / "arms" / arm
    return {"workspace": workspace_tree(root / "workspace")}
