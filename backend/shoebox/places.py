"""Place names on photos: a location (general area), country, state and city.

Photos point at a PlaceName by id; people only ever see and type names. A typed name matches an
existing one whatever its capitals or spacing ("cape  cod" is Cape Cod), and renaming a name (or
merging it into another) changes every photo with it at once, as one undoable edit."""

from __future__ import annotations

from typing import Iterable, Optional

from sqlmodel import Session, select

from . import editlog
from .models import Photo, PlaceName

KINDS = ("location", "country", "state", "city")
FIELD = {k: f"{k}_id" for k in KINDS}  # the photo column for each kind


def tidy(text: str) -> str:
    """ "  Cape   Cod " → "Cape Cod"."""
    return " ".join(text.split())


def key_of(text: str) -> str:
    """How names are matched: tidied, any case ("cape cod")."""
    return tidy(text).casefold()


def find(s: Session, kind: str, text: str) -> Optional[PlaceName]:
    return s.exec(select(PlaceName).where(PlaceName.kind == kind, PlaceName.key == key_of(text))).first()


def name_for(s: Session, kind: str, text: str) -> tuple[Optional[PlaceName], list]:
    """The name to point a photo at for what was typed (None for blank), plus the edit-log change
    that adds it if it's new (so undoing the edit removes the name it created)."""
    if not tidy(text):
        return None, []
    row = find(s, kind, text)
    if row is not None:
        return row, []
    row = PlaceName(kind=kind, name=tidy(text), key=key_of(text))
    s.add(row)
    s.flush()
    return row, [(row, editlog.CREATED, True)]


def set_changes(s: Session, photos: Iterable[Photo], values: dict[str, Optional[str]]) -> list:
    """Edit-log changes setting these kinds (None: leave alone, "": clear) on the photos."""
    changes: list = []
    photos = list(photos)
    for kind, text in values.items():
        if text is None:
            continue
        row, created = name_for(s, kind, text)
        changes += created
        changes += [(p, FIELD[kind], row.id if row else None) for p in photos]
    return changes


def names(s: Session) -> dict[int, str]:
    """Every name by id (for building many photos' places at once)."""
    return {r.id: r.name for r in s.exec(select(PlaceName)).all()}


def place_of(p: Photo, by_id: dict[int, str]) -> dict[str, Optional[str]]:
    """A photo's place as names: {"location": …, "country": …, "state": …, "city": …}."""
    return {k: by_id.get(getattr(p, FIELD[k])) if getattr(p, FIELD[k]) else None for k in KINDS}


def photo_count(s: Session, row: PlaceName) -> int:
    from sqlalchemy import func

    col = getattr(Photo, FIELD[row.kind])
    return s.exec(select(func.count()).select_from(Photo).where(col == row.id)).one()


def rename(s: Session, row: PlaceName, new_name: str, merge: bool = False) -> tuple[Optional[str], Optional[PlaceName]]:
    """Rename a name everywhere. If another name of the same kind already reads that way (any case),
    the photos are moved to it and this one goes ("merge"), but only when ``merge`` says so; else
    nothing changes and that other name is returned. Returns (edit batch id, name merged into)."""
    new_name = tidy(new_name)
    if not new_name:
        raise ValueError("a name can't be blank")
    other = find(s, row.kind, new_name)
    if other is not None and other.id != row.id:
        if not merge:
            return None, other
        col = getattr(Photo, FIELD[row.kind])
        photos = s.exec(select(Photo).where(col == row.id)).all()
        changes = [(p, FIELD[row.kind], other.id) for p in photos] + [(row, editlog.DELETED, True)]
        return editlog.record(s, changes, f"merge {row.kind} {row.name!r} into {other.name!r} ({len(photos)} photo(s))"), other
    changes = [(row, "name", new_name), (row, "key", key_of(new_name))]
    return editlog.record(s, changes, f"rename {row.kind} {row.name!r} to {new_name!r}"), None
