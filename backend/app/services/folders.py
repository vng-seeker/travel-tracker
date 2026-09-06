"""Folder-tree helpers.

Folders form a per-trip forest via `Folder.parent_id` (NULL = root). Access and
downloads are recursive: granting/zipping a folder includes its whole subtree.
"""
from sqlalchemy.orm import Session

from ..models import Folder


def _children_map(db: Session, trip_id: int) -> dict[int | None, list[int]]:
    rows = db.query(Folder.id, Folder.parent_id).filter(Folder.trip_id == trip_id).all()
    children: dict[int | None, list[int]] = {}
    for fid, pid in rows:
        children.setdefault(pid, []).append(fid)
    return children


def descendant_ids(db: Session, trip_id: int, root_ids: set[int]) -> set[int]:
    """All folder ids in the subtrees rooted at `root_ids` (roots included)."""
    if not root_ids:
        return set()
    children = _children_map(db, trip_id)
    out: set[int] = set()
    stack = list(root_ids)
    while stack:
        fid = stack.pop()
        if fid in out:
            continue
        out.add(fid)
        stack.extend(children.get(fid, []))
    return out


def folder_and_descendants(db: Session, folder_id: int) -> set[int]:
    """Subtree of a single folder (inclusive)."""
    folder = db.query(Folder).filter(Folder.id == folder_id).first()
    if not folder:
        return {folder_id}
    return descendant_ids(db, folder.trip_id, {folder_id})


def ancestor_ids(db: Session, folder_id: int) -> list[int]:
    """Folder ids from `folder_id`'s parent up to the root (excludes itself)."""
    out: list[int] = []
    seen: set[int] = set()
    row = db.query(Folder.parent_id).filter(Folder.id == folder_id).first()
    pid = row[0] if row else None
    while pid is not None and pid not in seen:
        seen.add(pid)
        out.append(pid)
        row = db.query(Folder.parent_id).filter(Folder.id == pid).first()
        pid = row[0] if row else None
    return out


def would_create_cycle(db: Session, folder_id: int, new_parent_id: int | None) -> bool:
    """True if re-parenting `folder_id` under `new_parent_id` would form a cycle
    (new parent is the folder itself or one of its descendants)."""
    if new_parent_id is None:
        return False
    return new_parent_id in folder_and_descendants(db, folder_id)
