"""Photo edits used by the API and restore. All changes go through the edit log."""

from __future__ import annotations

from typing import Any, Optional

from sqlmodel import Session, select

from . import editlog, places
from .dates import PartialDate, parse_partial_date, with_months
from .models import EventInstance, EventKind, Photo

TRUSTED_FIELDS = ("t_year", "t_month", "t_day", "t_min", "t_max", "t_precision", "t_months", "t_source")


def with_dup_group(session: Session, photos: list[Photo]) -> list[Photo]:
    """Expand a selection to include every member of each photo's duplicate group."""
    ids = {p.id for p in photos}
    gids = {p.dup_group_id for p in photos if p.dup_group_id is not None}
    out = list(photos)
    if gids:
        for p in session.exec(select(Photo).where(Photo.dup_group_id.in_(gids))).all():
            if p.id not in ids:
                ids.add(p.id)
                out.append(p)
    return out


def dup_group_ids(
    photos: list[Photo], max_distance: int, not_dup_of: Optional[dict[int, list[str]]] = None
) -> dict[int, Optional[int]]:
    """Each photo's duplicate group (the group's lowest id), or None when it has no duplicate.
    Pairs marked "not duplicates" (``not_dup_of``, else each photo's own list) aren't linked."""
    from .images import hamming_groups

    by_sha = {p.sha256: p.id for p in photos}
    marks = not_dup_of if not_dup_of is not None else {p.id: p.not_dup_of or [] for p in photos}
    apart = {frozenset((pid, by_sha[sha])) for pid, shas in marks.items() for sha in shas if sha in by_sha}
    hashes = {p.id: p.phash for p in photos if p.phash}
    groups = hamming_groups(hashes, max_distance, apart)
    group_of = {pid: g[0] for g in groups for pid in g}
    return {p.id: group_of.get(p.id) for p in photos}


def get_or_create_instance(
    session: Session, kind: EventKind, year: Optional[int], label: Optional[str] = None
) -> EventInstance:
    label = (label or "").strip() or (f"{kind.name} {year}" if year else kind.name)
    inst = session.exec(
        select(EventInstance).where(EventInstance.kind_id == kind.id, EventInstance.label == label)
    ).first()
    if inst is None:
        inst = EventInstance(kind_id=kind.id, label=label, year=year, month=kind.month, day=kind.day)
        session.add(inst)
        session.flush()
    return inst


def date_changes(p: Photo, pd: Optional[PartialDate], source: str) -> list[tuple[Photo, str, Any]]:
    values = pd.as_trusted(source) if pd else dict.fromkeys(TRUSTED_FIELDS)
    return [(p, f, values[f]) for f in TRUSTED_FIELDS]


def event_date(inst: EventInstance) -> Optional[PartialDate]:
    if inst.year is None:
        return None
    if inst.month and inst.day:
        return PartialDate(year=inst.year, month=inst.month, day=inst.day, min=inst.year, max=inst.year, precision="day")
    return PartialDate(year=inst.year, min=inst.year, max=inst.year)


def bulk_update(
    session: Session,
    photo_ids: list[int],
    *,
    date: Optional[str] = None,
    months: Optional[list[int]] = None,
    clear_date: bool = False,
    event_kind_id: Optional[int] = None,
    event_label: Optional[str] = None,
    event_instance_id: Optional[int] = None,
    remove_event_ids: Optional[list[int]] = None,
    clear_event: bool = False,
    caption: Optional[str] = None,
    country: Optional[str] = None,
    state: Optional[str] = None,
    city: Optional[str] = None,
    location: Optional[str] = None,
    rotate_by: Optional[int] = None,
    source: str = "manual",
    description: str = "",
) -> Optional[str]:
    photos = list(session.exec(select(Photo).where(Photo.id.in_(photo_ids))).all())
    if not photos:
        return None
    # Tags are shared across duplicate groups; rotation is per file.
    tagged = with_dup_group(session, photos)
    changes: list[tuple[Any, str, Any]] = []

    pd = with_months(parse_partial_date(date), months) if date else None
    if months and not date:
        raise ValueError("months need a year")

    inst: Optional[EventInstance] = None
    if event_instance_id is not None:
        inst = session.get(EventInstance, event_instance_id)
        if inst is None:
            raise ValueError(f"event instance {event_instance_id} not found")
    elif event_kind_id is not None:
        kind = session.get(EventKind, event_kind_id)
        if kind is None:
            raise ValueError(f"event kind {event_kind_id} not found")
        year = pd.year if pd and pd.precision in ("day", "month", "year") else None
        if year is None and pd is None:
            years = {p.t_year for p in photos if p.t_year and p.t_precision in ("day", "month", "year")}
            year = years.pop() if len(years) == 1 else None
        inst = get_or_create_instance(session, kind, year, event_label)
    ev_date = event_date(inst) if inst is not None else None
    # "1985" + Christmas means Dec 25, 1985: a fixed-date holiday refines a bare year.
    if pd and pd.precision == "year" and ev_date and ev_date.precision == "day" and ev_date.year == pd.year:
        pd = ev_date
    if pd or clear_date:
        for p in tagged:
            changes += date_changes(p, pd, source)

    # Events are a set per photo: an event given is added to it, remove_event_ids taken out of it,
    # clear_event empties it. Taking an event off leaves a date it gave alone (as clearing always has).
    if inst is not None or remove_event_ids or clear_event:
        drop = set(remove_event_ids or [])
        for p in tagged:
            now = [] if clear_event else [e for e in (p.event_ids or []) if e not in drop]
            if inst is not None and inst.id not in now:
                now.append(inst.id)
            changes.append((p, "event_ids", now))
    if inst is not None:
        for p in tagged:
            # An event with a known date dates photos that have no trusted date of their own.
            if pd is None and ev_date and (p.t_year is None or p.t_source == "event"):
                changes += date_changes(p, ev_date, "event")

    if caption is not None:
        for p in tagged:
            changes.append((p, "caption", caption.strip() or None))

    # Place: None leaves a field alone, "" clears it. Names, matched whatever their capitals; the
    # photos point at them by id (places.py), and a new name is added in the same undoable edit.
    place = {"country": country, "state": state, "city": city, "location": location}
    changes += places.set_changes(session, tagged, place)

    if rotate_by:
        if rotate_by % 90:
            raise ValueError("photos rotate in steps of 90 degrees")
        for p in photos:
            changes.append((p, "rotation", (p.rotation + rotate_by) % 360))
            changes.append((p, "rotation_source", "manual"))
            # Look for faces again the right way up. A progress marker, not an edit: the faces
            # job changes it seconds later, which would make the rotation impossible to undo.
            p.faces_model_ver = 0

    if not description:
        parts = []
        if pd:
            parts.append(f"date {date}")
        if clear_date:
            parts.append("clear date")
        if inst:
            parts.append(f"event {inst.label}")
        if remove_event_ids:
            parts.append("remove event")
        if clear_event:
            parts.append("clear event")
        if caption is not None:
            parts.append("caption")
        if any(v is not None for v in place.values()):
            parts.append("place")
        if rotate_by:
            parts.append(f"rotate {rotate_by}")
        description = f"{', '.join(parts) or 'edit'} on {len(photos)} photo(s)"
    return editlog.record(session, changes, description)


def set_keeper(session: Session, photo_id: int) -> Optional[str]:
    p = session.get(Photo, photo_id)
    if p is None or p.dup_group_id is None:
        return None
    members = session.exec(select(Photo).where(Photo.dup_group_id == p.dup_group_id)).all()
    changes = [(m, "is_dup_keeper", m.id == p.id) for m in members]
    return editlog.record(session, changes, f"keep {p.rel_path} in duplicate group")


def not_duplicates(session: Session, photo_id: int, only_this: bool = False) -> Optional[str]:
    """Split a duplicate group someone says is wrong: every photo in it apart from every other, or
    (only_this) just this photo apart from the rest. Remembered by sha256, so Import keeps them apart."""
    from .config import get_settings

    p = session.get(Photo, photo_id)
    if p is None or p.dup_group_id is None:
        return None
    members = session.exec(select(Photo).where(Photo.dup_group_id == p.dup_group_id)).all()
    if only_this:
        new = {m.id: {o.sha256 for o in members if o.id != m.id} if m.id == p.id else {p.sha256} for m in members}
    else:
        new = {m.id: {o.sha256 for o in members if o.id != m.id} for m in members}
    marks = {m.id: sorted(set(m.not_dup_of or []) | new[m.id]) for m in members}
    # Regroup just this group: taking links away can split it, never join it to another.
    groups = dup_group_ids(members, get_settings().dup_phash_distance, marks)
    changes: list[tuple[Any, str, Any]] = []
    for m in members:
        changes += [(m, "not_dup_of", marks[m.id]), (m, "dup_group_id", groups[m.id])]
        if groups[m.id] is None:
            changes.append((m, "is_dup_keeper", False))
    what = f"{p.rel_path} is not a duplicate" if only_this else f"{len(members)} photos are not duplicates"
    return editlog.record(session, changes, what)


def keep_all(session: Session, photo_id: int) -> Optional[str]:
    """Keep every photo in this one's duplicate group: Export then writes each of them."""
    p = session.get(Photo, photo_id)
    if p is None or p.dup_group_id is None:
        return None
    members = session.exec(select(Photo).where(Photo.dup_group_id == p.dup_group_id)).all()
    changes = [(m, "is_dup_keeper", True) for m in members]
    return editlog.record(session, changes, f"keep all {len(members)} in duplicate group")
