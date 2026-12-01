"""HTTP API used by the web UI."""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime
from pathlib import PurePosixPath
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from sqlalchemy import case, func
from sqlmodel import Session, col, select

from . import editlog, jobs, places, services
from .backs import loose_open, paired_open
from .config import get_settings
from .dates import DateParseError, format_partial, parse_partial_date
from .db import get_session
from .images import ensure_thumb
from .models import Album, BackText, Edit, EditBatch, EventInstance, EventKind, Job, LooseBack, Photo

router = APIRouter(prefix="/api")

Status = Literal["untagged", "inferred", "reviewed"]


# --- schemas ---------------------------------------------------------------------


class AlbumOut(BaseModel):
    id: int
    name: str
    rel_path: str
    sort_order: int
    count: int
    dated: int
    missing: bool
    loose_backs: int
    loose_backs_undated: int
    paired_backs: int
    paired_backs_undated: int


class PhotoSummary(BaseModel):
    id: int
    sha256: str
    rel_path: str
    album_id: int
    album_index: int
    rotation: int
    rotation_source: str
    back_sha256: Optional[str]
    year: Optional[int]
    date_label: str
    status: Status
    date_source: Optional[str]
    confidence: Optional[float]
    # The photo's events (EventInstance ids), and their labels joined for showing: "Christmas 1985 · Party".
    event_ids: list[int]
    event_label: Optional[str]
    dup_group_id: Optional[int]
    is_dup_keeper: bool
    width: Optional[int]
    height: Optional[int]


class NearbyDate(BaseModel):
    photo_id: int
    offset: int  # files away in the album folder: negative = before this photo, positive = after
    label: str  # the date someone set on that photo, e.g. "1987-06-14", "1987-06", "1987"
    year: int


class TrustedDate(BaseModel):
    year: int
    month: Optional[int]
    day: Optional[int]
    precision: str  # day | month | year | range | decade
    min: Optional[int]
    max: Optional[int]
    months: Optional[list[int]]


class PhotoDetail(PhotoSummary):
    album_name: str
    # The nearest photo before and after this one in its album (within estimate.SURROUNDING
    # files) that has a date someone set: offered as "same date as" / "similar date" choices.
    nearby_dates: list[NearbyDate]
    # The folder holding the original on the Mac (PHOTO_ROOT from private/.env plus the album
    # path), for pasting into Finder's Go to Folder. None when PHOTO_ROOT isn't known (CLI, tests).
    source_folder: Optional[str] = None
    back_rel_path: Optional[str]
    caption: Optional[str]
    country: Optional[str]
    state: Optional[str]
    city: Optional[str]
    location: Optional[str]  # a general area, exported as a keyword
    scan_datetime: Optional[str]
    trusted_label: str
    # The date a person set, in parts (for filling in date boxes); None when there's none.
    trusted: Optional[TrustedDate]
    inferred_label: str
    inferred_confidence: Optional[float]
    inferred_source: Optional[str]
    back_date_label: str
    back_date_source: Optional[str]
    back_candidates: list[dict]
    back_transcription: Optional[str]
    dup_members: list[int]
    file_size: int
    fixity_ok: Optional[bool]
    fixity_checked_at: Optional[datetime]


class PhotoPage(BaseModel):
    total: int
    items: list[PhotoSummary]
    # Where `items` starts in the whole list (the page asked for with `around` is found here).
    offset: int = 0
    # One page of a longer list: how many photos the whole list has in each group on this page
    # (album id, or year / "none" by date), for the headings' counts.
    groups: dict[str, int] = {}


class BulkUpdate(BaseModel):
    ids: list[int]
    date: Optional[str] = None
    # With a year, range or decade in `date`: the months it was in, not known which (1-12).
    months: Optional[list[int]] = None
    clear_date: bool = False
    event_kind_id: Optional[int] = None
    event_label: Optional[str] = None
    # Adds that event (photos can have several); remove_event_ids takes some off, clear_event all.
    event_instance_id: Optional[int] = None
    remove_event_ids: Optional[list[int]] = None
    clear_event: bool = False
    caption: Optional[str] = None
    # Place: omit to leave a field alone, "" to clear it.
    country: Optional[str] = None
    state: Optional[str] = None
    city: Optional[str] = None
    location: Optional[str] = None  # a general area ("Cape Cod"): omit to leave alone, "" to clear
    rotate_by: Optional[int] = None
    date_source: Literal["manual", "back", "accepted"] = "manual"


class BulkResult(BaseModel):
    batch_id: Optional[str]
    photos: list[PhotoSummary]


class UndoRequest(BaseModel):
    batch_id: Optional[str] = None
    skip: bool = False  # mark a blocked batch undone without changing anything


class UndoResult(BaseModel):
    undone: Optional[str]
    batch_id: Optional[str] = None
    description: Optional[str] = None
    reverted: int
    conflicts: list[dict]
    blocked: bool = False  # everything it changed was changed again since; nothing reverted
    skipped: bool = False


class EditBatchOut(BaseModel):
    id: str
    ts: datetime
    description: str
    actor: str
    undone: bool
    edits: int = 0  # changes an undo would revert (bookkeeping fields not counted)


class EventKindIn(BaseModel):
    name: str
    month: Optional[int] = None
    day: Optional[int] = None


class EventKindOut(EventKindIn):
    id: int
    builtin: bool


class EventInstanceOut(BaseModel):
    id: int
    kind_id: int
    label: str
    year: Optional[int]
    count: int


class ParsedDate(BaseModel):
    ok: bool
    label: str = ""
    error: str = ""


class NeighbourOut(BaseModel):
    id: int
    sha256: str
    rotation: int
    rel_path: str
    distance: int
    date_label: str
    status: Status
    inferred_source: Optional[str]


class BackOut(BaseModel):
    kind: Literal["loose", "paired"]
    id: int
    album_id: int
    album_name: str
    rel_path: str
    sha256: str
    date_label: str
    source: Optional[str]
    confidence: Optional[float]
    candidates: list[dict]
    transcription: Optional[str]
    neighbours: list[NeighbourOut]


class BackDate(BaseModel):
    date: Optional[str] = None  # "1978-10" or "1978"; empty/None clears


class JobIn(BaseModel):
    type: Literal[
        "ingest", "orient", "read_backs", "estimate", "evaluate", "claude_backs", "faces", "cluster", "export", "backup",
        "fixity", "restore", "accept_guesses", "faces_deep",
    ]
    params: dict = {}


class JobOut(BaseModel):
    id: int
    type: str
    state: str
    params: dict
    progress: int
    total: int
    message: str
    result: dict
    error: Optional[str]
    created_at: datetime
    started_at: Optional[datetime]
    finished_at: Optional[datetime]


class ClaudeEstimate(BaseModel):
    scope: str
    backs: int
    model: str
    input_tokens: int
    cost_low_usd: float
    cost_high_usd: float
    has_api_key: bool


class Stats(BaseModel):
    photos: int
    reviewed: int
    inferred: int
    untagged: int
    with_back: int
    duplicate_groups: int
    albums: int


# --- helpers ---------------------------------------------------------------------


def _has_event(ids):
    """Photos with any of these events (event_ids is a JSON list)."""
    each = func.json_each(Photo.event_ids).table_valued("value")
    return select(each.c.value).where(each.c.value.in_(list(ids))).exists()


def _status(p: Photo) -> Status:
    if p.t_year is not None:
        return "reviewed"
    if p.i_year is not None:
        return "inferred"
    return "untagged"


def _labels(s: Session) -> dict[int, str]:
    return {i.id: i.label for i in s.exec(select(EventInstance)).all()}


def summarize(p: Photo, labels: dict[int, str]) -> PhotoSummary:
    if p.t_year is not None:
        label = format_partial(p.t_year, p.t_month, p.t_day, p.t_precision, p.t_min, p.t_max, p.t_months)
        year, source = p.t_year, p.t_source
    elif p.i_year is not None:
        label = "≈" + format_partial(p.i_year, p.i_month, None, p.i_precision, p.i_min, p.i_max)
        year, source = p.i_year, "inferred"
    else:
        label, year, source = "", None, None
    return PhotoSummary(
        id=p.id,
        sha256=p.sha256,
        rel_path=p.rel_path,
        album_id=p.album_id,
        album_index=p.album_index,
        rotation=p.rotation,
        rotation_source=p.rotation_source,
        back_sha256=p.back_sha256,
        year=year,
        date_label=label,
        status=_status(p),
        date_source=source,
        confidence=p.i_confidence if p.t_year is None else None,
        event_ids=list(p.event_ids or []),
        event_label=" · ".join(labels[e] for e in (p.event_ids or []) if e in labels) or None,
        dup_group_id=p.dup_group_id,
        is_dup_keeper=p.is_dup_keeper,
        width=p.width,
        height=p.height,
    )




def _month_label(year: Optional[int], month: Optional[int]) -> str:
    if year is None:
        return ""
    return f"{year:04d}-{month:02d}" if month else f"{year:04d}"


def _host_folder(rel_path: str) -> Optional[str]:
    """The original's folder as the Mac sees it. Inside Docker the photos are at /photos, but
    compose passes private/.env in, so PHOTO_ROOT still holds the Mac's own path."""
    root = os.environ.get("PHOTO_ROOT", "").strip()
    return str(PurePosixPath(root) / PurePosixPath(rel_path).parent) if root else None


def _nearby_dates(s: Session, p: Photo) -> list[NearbyDate]:
    from .estimate import SURROUNDING

    rows = s.exec(
        select(Photo).where(
            Photo.album_id == p.album_id, Photo.id != p.id, Photo.missing == False,  # noqa: E712
            Photo.t_year != None,  # noqa: E711
            Photo.list_index >= p.list_index - SURROUNDING, Photo.list_index <= p.list_index + SURROUNDING,
        )
    ).all()
    before = max((r for r in rows if r.list_index < p.list_index), key=lambda r: r.list_index, default=None)
    after = min((r for r in rows if r.list_index > p.list_index), key=lambda r: r.list_index, default=None)
    return [
        NearbyDate(photo_id=r.id, offset=r.list_index - p.list_index, year=r.t_year,
                   label=format_partial(r.t_year, r.t_month, r.t_day, r.t_precision, r.t_min, r.t_max, r.t_months))
        for r in (before, after) if r is not None
    ]


def _detail(s: Session, p: Photo) -> PhotoDetail:
    base = summarize(p, _labels(s))
    members = (
        s.exec(select(Photo.id).where(Photo.dup_group_id == p.dup_group_id)).all() if p.dup_group_id else []
    )
    return PhotoDetail(
        **base.model_dump(),
        album_name=s.get(Album, p.album_id).name,
        source_folder=_host_folder(p.rel_path),
        nearby_dates=_nearby_dates(s, p),
        back_rel_path=p.back_rel_path,
        caption=p.caption,
        **places.place_of(p, places.names(s)),
        scan_datetime=p.scan_datetime,
        trusted=TrustedDate(year=p.t_year, month=p.t_month, day=p.t_day, precision=p.t_precision or "year",
                            min=p.t_min, max=p.t_max, months=p.t_months) if p.t_year is not None else None,
        trusted_label=format_partial(p.t_year, p.t_month, p.t_day, p.t_precision, p.t_min, p.t_max, p.t_months),
        inferred_label=format_partial(p.i_year, p.i_month, None, p.i_precision, p.i_min, p.i_max),
        inferred_confidence=p.i_confidence,
        inferred_source=p.i_source,
        back_date_label=_month_label(p.back_year, p.back_month),
        back_date_source=p.back_source,
        back_candidates=p.back_candidates or [],
        back_transcription=(bt.transcription if (bt := s.exec(select(BackText).where(BackText.photo_id == p.id)).first()) else None),
        dup_members=list(members),
        file_size=p.file_size,
        fixity_ok=p.fixity_ok,
        fixity_checked_at=p.fixity_checked_at,
    )


# --- albums & photos -----------------------------------------------------------


@router.get("/albums", response_model=list[AlbumOut])
def list_albums(s: Session = Depends(get_session)):
    counts = dict(
        s.exec(select(Photo.album_id, func.count()).where(Photo.missing == False).group_by(Photo.album_id)).all()  # noqa: E712
    )
    dated = dict(
        s.exec(
            select(Photo.album_id, func.count())
            .where(Photo.missing == False, (Photo.t_year != None) | (Photo.i_year != None))  # noqa: E711,E712
            .group_by(Photo.album_id)
        ).all()
    )
    live_loose = select(LooseBack.album_id, func.count()).where(LooseBack.missing == False)  # noqa: E712
    loose = dict(s.exec(live_loose.group_by(LooseBack.album_id)).all())
    loose_undated = dict(s.exec(live_loose.where(loose_open()).group_by(LooseBack.album_id)).all())
    live_paired = select(Photo.album_id, func.count()).where(Photo.missing == False, Photo.back_sha256 != None)  # noqa: E711,E712
    paired = dict(s.exec(live_paired.group_by(Photo.album_id)).all())
    paired_undated = dict(s.exec(live_paired.where(paired_open()).group_by(Photo.album_id)).all())
    return [
        AlbumOut(
            id=a.id, name=a.name, rel_path=a.rel_path, sort_order=a.sort_order,
            count=counts.get(a.id, 0), dated=dated.get(a.id, 0), missing=a.missing,
            loose_backs=loose.get(a.id, 0), loose_backs_undated=loose_undated.get(a.id, 0),
            paired_backs=paired.get(a.id, 0), paired_backs_undated=paired_undated.get(a.id, 0),
        )
        for a in s.exec(select(Album).order_by(Album.sort_order)).all()
    ]


@router.get("/photos", response_model=PhotoPage)
def list_photos(
    album_id: Optional[int] = None,
    person_id: Optional[int] = None,
    status: Optional[Status] = None,
    duplicates: bool = False,
    event_instance_id: Optional[int] = None,
    ids: Optional[str] = Query(None, description="only these photos: comma-separated ids (e.g. one Check group)"),
    albums: Optional[str] = Query(None, description="comma-separated album ids; any of them"),
    years: Optional[str] = Query(None, description="comma-separated years (entered, else estimated); any of them"),
    people: Optional[str] = Query(None, description="comma-separated person ids"),
    people_mode: Literal["all", "any"] = "all",
    pair: Optional[str] = Query(None, description='two person ids, "A,B": photos with an "A or B" face (twins)'),
    events: Optional[str] = Query(None, description="comma-separated event instance ids; any of them"),
    order: Literal["album", "chrono", "confidence"] = "album",
    offset: int = 0,
    limit: int = Query(20000, ge=1, le=50000),
    around: Optional[int] = Query(None, description="the page (of `limit`) that holds this photo, instead of `offset`"),
    s: Session = Depends(get_session),
):
    q = select(Photo).join(Album).where(Photo.missing == False)  # noqa: E712
    if album_id is not None:
        q = q.where(Photo.album_id == album_id)
    if status == "reviewed":
        q = q.where(Photo.t_year != None)  # noqa: E711
    elif status == "inferred":
        q = q.where(Photo.t_year == None, Photo.i_year != None)  # noqa: E711
    elif status == "untagged":
        q = q.where(Photo.t_year == None, Photo.i_year == None)  # noqa: E711
    if duplicates:
        q = q.where(Photo.dup_group_id != None)  # noqa: E711
    if event_instance_id is not None:
        q = q.where(_has_event([event_instance_id]))
    if ids is not None:
        q = q.where(Photo.id.in_(_id_list(ids, "ids")))
    # Multi-select filters: any of the values within one, all of the filters together.
    if albums:
        q = q.where(Photo.album_id.in_(_id_list(albums, "albums")))
    if years:
        q = q.where(func.coalesce(Photo.t_year, Photo.i_year).in_(_id_list(years, "years")))
    if events:
        q = q.where(_has_event(_id_list(events, "events")))
    if people or person_id is not None or pair:
        from .models import Face
        from .people import faces_of, pair_faces

        named = select(Face.photo_id).where(Face.ignored == False)  # noqa: E712
    # Whose faces count is people.faces_of: a "one of two" face counts for either person, except
    # for twins, whose own photos are the ones confirmed as them (the pair has its own, below).
    if people:
        chosen = sorted(_id_list(people, "people"))
        if people_mode == "any":
            any_of = faces_of(s, chosen[0])
            for pid in chosen[1:]:
                any_of = any_of | faces_of(s, pid)
            q = q.where(Photo.id.in_(named.where(any_of)))
        else:
            for pid in chosen:  # every one of them is in the photo
                q = q.where(Photo.id.in_(named.where(faces_of(s, pid))))
    if person_id is not None:
        q = q.where(Photo.id.in_(named.where(faces_of(s, person_id))))
    if pair:
        two = sorted(_id_list(pair, "pair"))
        if len(two) != 2:
            raise HTTPException(422, "pair is two person ids")
        q = q.where(Photo.id.in_(named.where(pair_faces(*two))))
    total = s.exec(select(func.count()).select_from(q.subquery())).one()
    if order == "chrono":
        eff = func.coalesce(Photo.t_year, Photo.i_year)
        q = q.order_by(
            case((eff == None, 1), else_=0), eff,  # noqa: E711
            func.coalesce(Photo.t_month, 7), func.coalesce(Photo.t_day, 1),
            Album.sort_order, Photo.album_index,
        )
    elif order == "confidence":  # review queue: least sure first
        q = q.order_by(case((Photo.i_confidence == None, 1), else_=0), Photo.i_confidence, Album.sort_order, Photo.album_index)  # noqa: E711
    elif duplicates:
        q = q.order_by(Photo.dup_group_id, Photo.id)
    else:
        q = q.order_by(Album.sort_order, Photo.album_index)
    if around is not None:
        order_ids = s.exec(q.with_only_columns(Photo.id)).all()
        offset = (order_ids.index(around) // limit) * limit if around in order_ids else 0
    rows = s.exec(q.offset(offset).limit(limit)).all()
    labels = _labels(s)
    groups: dict[str, int] = {}
    if rows and (offset > 0 or len(rows) < total) and order in ("album", "chrono") and not duplicates:
        # Count each group on this page across the whole (filtered) list.
        filtered = q.order_by(None).subquery()
        if order == "chrono":
            year = func.coalesce(filtered.c.t_year, filtered.c.i_year)
            for y, n in s.exec(select(year, func.count()).group_by(year)).all():
                groups["none" if y is None else str(y)] = n
            want = {str(p.t_year if p.t_year is not None else p.i_year) if (p.t_year, p.i_year) != (None, None) else "none" for p in rows}
        else:
            for a, n in s.exec(select(filtered.c.album_id, func.count()).group_by(filtered.c.album_id)).all():
                groups[str(a)] = n
            want = {str(p.album_id) for p in rows}
        groups = {k: v for k, v in groups.items() if k in want}
    return PhotoPage(total=total, offset=offset, groups=groups, items=[summarize(p, labels) for p in rows])


def _id_list(text: str, name: str) -> set[int]:
    try:
        return {int(i) for i in text.split(",") if i.strip()}
    except ValueError:
        raise HTTPException(422, f"{name} must be comma-separated numbers")


class CollectionOut(BaseModel):
    id: str
    name: str
    current: bool


@router.get("/collections", response_model=list[CollectionOut])
def list_collections():
    """The configured collections, and which one this request is working on (the UI's picker)."""
    from .config import CURRENT_COLLECTION, collections

    now = CURRENT_COLLECTION.get()
    return [CollectionOut(id=c.id, name=c.name, current=c.id == now) for c in collections()]


class SettingsOut(BaseModel):
    # "Ana or Ben?" is suggested when two known twins' match scores are within this many
    # percentage points (the % shown on name guesses). Per collection.
    twin_margin_percent: int
    twin_margin_default: int
    # At most one database snapshot per this many minutes after jobs (0 = after every job).
    snapshot_gap_minutes: int
    snapshot_gap_default: int


class SettingsIn(BaseModel):
    # Each one is saved only if given.
    twin_margin_percent: Optional[int] = Field(None, ge=0, le=50)
    snapshot_gap_minutes: Optional[int] = Field(None, ge=0, le=1440)


def _settings_out(s: Session) -> SettingsOut:
    from .backup import SNAPSHOT_GAP_DEFAULT, SNAPSHOT_GAP_KEY
    from .db import get_meta
    from .matching import TWIN_MARGIN, twin_margin

    return SettingsOut(
        twin_margin_percent=round(twin_margin(s) * 100), twin_margin_default=round(TWIN_MARGIN * 100),
        snapshot_gap_minutes=int(get_meta(s, SNAPSHOT_GAP_KEY, SNAPSHOT_GAP_DEFAULT)), snapshot_gap_default=SNAPSHOT_GAP_DEFAULT,
    )


@router.get("/settings", response_model=SettingsOut)
def get_settings_api(s: Session = Depends(get_session)):
    return _settings_out(s)


@router.put("/settings", response_model=SettingsOut)
def save_settings(body: SettingsIn, s: Session = Depends(get_session)):
    from .backup import SNAPSHOT_GAP_KEY
    from .db import set_meta
    from .matching import TWIN_MARGIN_KEY, twin_margin

    if body.snapshot_gap_minutes is not None:
        set_meta(s, SNAPSHOT_GAP_KEY, body.snapshot_gap_minutes)
        s.commit()
    if body.twin_margin_percent is not None and round(twin_margin(s) * 100) != body.twin_margin_percent:
        set_meta(s, TWIN_MARGIN_KEY, body.twin_margin_percent)
        s.commit()
        jobs.enqueue("estimate")  # re-suggest names with the new margin
    return _settings_out(s)


class YearCount(BaseModel):
    year: int
    count: int


@router.get("/years", response_model=list[YearCount])
def photo_years(s: Session = Depends(get_session)):
    """Each year with photos (entered date, else estimate), for the year filter."""
    eff = func.coalesce(Photo.t_year, Photo.i_year)
    rows = s.exec(
        select(eff, func.count()).where(Photo.missing == False, eff != None).group_by(eff).order_by(eff)  # noqa: E711,E712
    ).all()
    return [YearCount(year=y, count=n) for y, n in rows]


@router.get("/recent-years", response_model=list[int])
def recent_years(limit: int = Query(20, le=200), s: Session = Depends(get_session)):
    """Years set as an exact date (a year, a month of it, or a day), the most recently set first, from
    the edit log (undone edits don't count): the Exact box's recent years and year list. Ranges,
    decades and sets of months aren't exact, so they're left out."""
    rows = s.exec(
        select(Edit.batch_id, Edit.entity_id, Edit.field, Edit.new, EditBatch.ts)
        .join(EditBatch, EditBatch.id == Edit.batch_id)
        .where(Edit.entity == "photo", Edit.field.in_(("t_year", "t_precision", "t_months", "t_min", "t_max")),
               EditBatch.undone == False)  # noqa: E712
    ).all()
    sets: dict[tuple[str, int], dict] = {}
    for batch, photo, field, value, ts in rows:
        sets.setdefault((batch, photo), {"ts": ts})[field] = value
    out: list[int] = []
    for d in sorted(sets.values(), key=lambda d: d["ts"], reverse=True):
        year = d.get("t_year")
        # Only what changed is logged: one year to another keeps the precision, but moves min and max.
        exact = d.get("t_precision") in ("day", "month", "year") if "t_precision" in d else d.get("t_min") == d.get("t_max") == year
        if isinstance(year, int) and exact and not d.get("t_months") and year not in out:
            out.append(year)
            if len(out) == limit:
                break
    return out


@router.get("/photos/{photo_id}", response_model=PhotoDetail)
def get_photo(photo_id: int, s: Session = Depends(get_session)):
    p = s.get(Photo, photo_id)
    if p is None:
        raise HTTPException(404, "photo not found")
    return _detail(s, p)


@router.patch("/photos", response_model=BulkResult)
def update_photos(body: BulkUpdate, s: Session = Depends(get_session)):
    try:
        batch = services.bulk_update(
            s, body.ids, source=body.date_source, **body.model_dump(exclude={"ids", "date_source"})
        )
    except (DateParseError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    s.commit()
    if body.rotate_by:
        jobs.enqueue("faces")
    if body.date or body.clear_date or body.event_kind_id or body.event_instance_id or body.remove_event_ids or body.clear_event:
        jobs.enqueue("estimate")  # new anchors re-date the neighbours
    affected = set(body.ids)
    for p in s.exec(select(Photo).where(col(Photo.id).in_(body.ids))).all():
        if p.dup_group_id:
            affected |= set(s.exec(select(Photo.id).where(Photo.dup_group_id == p.dup_group_id)).all())
    labels = _labels(s)
    photos = s.exec(select(Photo).where(col(Photo.id).in_(affected))).all()
    return BulkResult(batch_id=batch, photos=[summarize(p, labels) for p in photos])


@router.post("/photos/{photo_id}/keeper", response_model=PhotoDetail)
def keep_photo(photo_id: int, s: Session = Depends(get_session)):
    services.set_keeper(s, photo_id)
    s.commit()
    return get_photo(photo_id, s)


class NotDuplicatesIn(BaseModel):
    only_this: bool = False  # just this photo apart from the rest, instead of splitting the whole group


@router.post("/photos/{photo_id}/not-duplicates", response_model=PhotoDetail)
def not_duplicates(photo_id: int, body: NotDuplicatesIn, s: Session = Depends(get_session)):
    """Split a wrongly grouped duplicate group (undoable; Import keeps the photos apart)."""
    services.not_duplicates(s, photo_id, only_this=body.only_this)
    s.commit()
    return get_photo(photo_id, s)


@router.post("/photos/{photo_id}/keep-all", response_model=PhotoDetail)
def keep_all_photos(photo_id: int, s: Session = Depends(get_session)):
    """Keep every photo in this one's duplicate group (all of them are exported)."""
    services.keep_all(s, photo_id)
    s.commit()
    return get_photo(photo_id, s)


@router.get("/parse-date", response_model=ParsedDate)
def parse_date(text: str):
    try:
        pd = parse_partial_date(text)
    except DateParseError as exc:
        return ParsedDate(ok=False, error=str(exc))
    return ParsedDate(ok=True, label=format_partial(pd.year, pd.month, pd.day, pd.precision, pd.min, pd.max, pd.months))


@router.get("/img/{sha}/{kind}/{rotation}.jpg")
def image(sha: str, kind: Literal["thumb", "preview"], rotation: int, s: Session = Depends(get_session)):
    settings = get_settings()
    p = s.exec(select(Photo).where(Photo.sha256 == sha)).first()
    rel = p.rel_path if p else None
    if p is None:
        p = s.exec(select(Photo).where(Photo.back_sha256 == sha)).first()
        rel = p.back_rel_path if p else None
    if rel is None:
        lb = s.exec(select(LooseBack).where(LooseBack.sha256 == sha)).first()
        rel = lb.rel_path if lb else None
    if rel is None:
        raise HTTPException(404, "image not found")
    size = settings.thumb_size if kind == "thumb" else settings.preview_size
    path = ensure_thumb(settings.photos_root / rel, sha, size, rotation)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000, immutable"})


# --- loose backs -----------------------------------------------------------------


def _loose_out(s: Session, lb: LooseBack, albums: dict[int, Album], window: int) -> BackOut:
    near = s.exec(
        select(Photo).where(
            Photo.album_id == lb.album_id,
            Photo.missing == False,  # noqa: E712
            Photo.list_index >= lb.list_index - window,
            Photo.list_index <= lb.list_index + window,
        ).order_by(Photo.list_index)
    ).all()
    labels = _labels(s)
    neighbours = []
    for p in near:
        sm = summarize(p, labels)
        neighbours.append(
            NeighbourOut(id=p.id, sha256=p.sha256, rotation=p.rotation, rel_path=p.rel_path,
                         distance=p.list_index - lb.list_index, date_label=sm.date_label, status=sm.status,
                         inferred_source=p.i_source)
        )
    return BackOut(
        kind="loose",
        id=lb.id, album_id=lb.album_id, album_name=albums[lb.album_id].name, rel_path=lb.rel_path,
        sha256=lb.sha256, date_label=_month_label(lb.d_year, lb.d_month), source=lb.d_source,
        confidence=lb.d_confidence, candidates=lb.candidates or [], transcription=lb.transcription,
        neighbours=neighbours,
    )


def _back_date_values(body: BackDate) -> tuple:
    if body.date and body.date.strip():
        try:
            pd = parse_partial_date(body.date)
        except DateParseError as exc:
            raise HTTPException(422, str(exc))
        if pd.precision not in ("year", "month", "day"):
            raise HTTPException(422, "enter a single year or month, e.g. 1978 or 1978-10")
        return (pd.year, pd.month, "manual", 1.0)
    return (None, None, "manual", None)  # "no date on this back" is also a decision


def _paired_out(s: Session, p: Photo, albums: dict[int, Album]) -> BackOut:
    sm = summarize(p, _labels(s))
    bt = s.exec(select(BackText).where(BackText.photo_id == p.id)).first()
    return BackOut(
        kind="paired", id=p.id, album_id=p.album_id, album_name=albums[p.album_id].name,
        rel_path=p.back_rel_path, sha256=p.back_sha256, date_label=_month_label(p.back_year, p.back_month),
        source=p.back_source, confidence=p.back_confidence, candidates=p.back_candidates or [],
        transcription=bt.transcription if bt else None,
        neighbours=[NeighbourOut(id=p.id, sha256=p.sha256, rotation=p.rotation, rel_path=p.rel_path, distance=0,
                                 date_label=sm.date_label, status=sm.status, inferred_source=p.i_source)],
    )


@router.get("/paired-backs", response_model=list[BackOut])
def paired_backs(album_id: Optional[int] = None, undated: bool = False, s: Session = Depends(get_session)):
    q = select(Photo).join(Album).where(Photo.missing == False, Photo.back_sha256 != None)  # noqa: E711,E712
    if album_id is not None:
        q = q.where(Photo.album_id == album_id)
    if undated:
        q = q.where(paired_open())
    albums = {a.id: a for a in s.exec(select(Album)).all()}
    return [_paired_out(s, p, albums) for p in s.exec(q.order_by(Album.sort_order, Photo.list_index)).all()]


@router.patch("/paired-backs/{photo_id}", response_model=BackOut)
def set_paired_back_date(photo_id: int, body: BackDate, s: Session = Depends(get_session)):
    from .estimate import run_estimates

    p = s.get(Photo, photo_id)
    if p is None or not p.back_sha256:
        raise HTTPException(404, "photo has no back scan")
    values = _back_date_values(body)
    editlog.record(
        s, [(p, f, v) for f, v in zip(("back_year", "back_month", "back_source", "back_confidence"), values)],
        f"date on back {p.back_rel_path.rsplit('/', 1)[-1]}",
    )
    s.commit()
    run_estimates(album_id=p.album_id)
    s.expire_all()
    albums = {a.id: a for a in s.exec(select(Album)).all()}
    return _paired_out(s, s.get(Photo, photo_id), albums)


@router.get("/loose-backs", response_model=list[BackOut])
def loose_backs(album_id: Optional[int] = None, undated: bool = False, s: Session = Depends(get_session)):
    q = select(LooseBack).join(Album).where(LooseBack.missing == False)  # noqa: E712
    if album_id is not None:
        q = q.where(LooseBack.album_id == album_id)
    if undated:
        q = q.where(loose_open())
    q = q.order_by(Album.sort_order, LooseBack.list_index)
    albums = {a.id: a for a in s.exec(select(Album)).all()}
    window = get_settings().loose_back_window
    return [_loose_out(s, lb, albums, window) for lb in s.exec(q).all()]


@router.patch("/loose-backs/{loose_id}", response_model=BackOut)
def set_loose_back_date(loose_id: int, body: BackDate, s: Session = Depends(get_session)):
    from .estimate import run_estimates

    lb = s.get(LooseBack, loose_id)
    if lb is None:
        raise HTTPException(404, "loose back not found")
    values = _back_date_values(body)
    editlog.record(
        s, [(lb, f, v) for f, v in zip(("d_year", "d_month", "d_source", "d_confidence"), values)],
        f"date on back {lb.rel_path.rsplit('/', 1)[-1]}",
    )
    s.commit()
    run_estimates(album_id=lb.album_id)
    s.expire_all()
    albums = {a.id: a for a in s.exec(select(Album)).all()}
    return _loose_out(s, s.get(LooseBack, loose_id), albums, get_settings().loose_back_window)


# --- edits ---------------------------------------------------------------------


@router.post("/undo", response_model=UndoResult)
def undo(body: UndoRequest, s: Session = Depends(get_session)):
    result = editlog.undo(s, body.batch_id, skip=body.skip, actor=editlog.CURRENT_ACTOR.get())
    rotated: list[int] = []
    if result["undone"] and not result.get("skipped"):
        rotated = list(s.exec(select(Edit.entity_id).where(
            Edit.batch_id == result["undone"], Edit.entity == "photo", Edit.field == "rotation")).all())
        for p in s.exec(select(Photo).where(col(Photo.id).in_(rotated))).all():
            p.faces_model_ver = 0  # look for faces again the right way up
            s.add(p)
    s.commit()
    if rotated:
        jobs.enqueue("faces")
    if result["undone"]:
        from .estimate import run_estimates

        run_estimates()  # the undone batch may have been a loose-back date; cheap at this scale
    return UndoResult(**result)


@router.get("/edits", response_model=list[EditBatchOut])
def recent_edits(limit: int = 30, shared: bool = False, s: Session = Depends(get_session)):
    """Newest first. By default the batches the Undo button takes back (from a browser: its own).
    With ``shared=true``, the batches no device owns (jobs, restore, CLI, older edits), which any
    device may undo by passing their id to /undo."""
    who = editlog.shared_batches() if shared else editlog.undoable(editlog.CURRENT_ACTOR.get())
    rows = s.exec(select(EditBatch).where(who).order_by(EditBatch.ts.desc()).limit(limit)).all()
    counts = dict(s.exec(
        select(Edit.batch_id, func.count())
        .where(col(Edit.batch_id).in_([r.id for r in rows]), col(Edit.field).not_in(editlog.STAGE_FIELDS))
        .group_by(Edit.batch_id)
    ).all()) if rows else {}
    return [EditBatchOut(**r.model_dump(), edits=counts.get(r.id, 0)) for r in rows]


# --- events --------------------------------------------------------------------


@router.get("/locations", response_model=list[str])
def locations(s: Session = Depends(get_session)):
    """Every location (general area) on a photo now, the most recently set first (by anyone, from
    the edit log; undone edits don't count), then the most used: the Location dropdown's order,
    so the same area is always the same keyword."""
    n = func.count().label("n")
    ids = dict(s.exec(select(Photo.location_id, n).where(Photo.location_id != None).group_by(Photo.location_id)).all())  # noqa: E711
    name = places.names(s)
    used = {name[i]: c for i, c in ids.items()}
    last: dict[str, datetime] = {}
    for value, ts in s.exec(
        select(Edit.new, EditBatch.ts).join(EditBatch, EditBatch.id == Edit.batch_id)
        .where(Edit.entity == "photo", Edit.field == "location_id", EditBatch.undone == False)  # noqa: E712
    ).all():
        loc = name.get(value) if isinstance(value, int) else None
        if loc in used and (loc not in last or ts > last[loc]):
            last[loc] = ts
    by_name = sorted(used, key=str.lower)
    # Newest first, then most used; ties stay A–Z (a reversed sort keeps equal items in order).
    return sorted(by_name, key=lambda loc: (last[loc].timestamp() if loc in last else float("-inf"), used[loc]), reverse=True)


class PlaceNameOut(BaseModel):
    id: int
    kind: Literal["location", "country", "state", "city"]
    name: str
    photos: int  # photos with it now (0: only in the Undo history; it can be removed)


class PlaceNameIn(BaseModel):
    name: str
    # Renaming onto another name of the same kind (any capitals): move its photos there and drop
    # this one. Without it, such a rename is refused (409) and says which name it would join.
    merge: bool = False


class PlaceNameResult(BaseModel):
    batch_id: Optional[str]
    name: PlaceNameOut  # the name the photos have now (after a merge, the one they joined)


def _place_name_out(s: Session, row) -> PlaceNameOut:
    return PlaceNameOut(id=row.id, kind=row.kind, name=row.name, photos=places.photo_count(s, row))


@router.get("/place-names", response_model=list[PlaceNameOut])
def place_names(kind: Optional[Literal["location", "country", "state", "city"]] = None, s: Session = Depends(get_session)):
    """Every location, country, state and city name, A–Z, with how many photos have it: the
    desktop's Places page, for fixing typos and capitals once for every photo."""
    from .models import PlaceName

    q = select(PlaceName)
    if kind:
        q = q.where(PlaceName.kind == kind)
    rows = sorted(s.exec(q).all(), key=lambda r: (places.KINDS.index(r.kind), r.key))
    return [_place_name_out(s, r) for r in rows]


@router.patch("/place-names/{name_id}", response_model=PlaceNameResult)
def rename_place_name(name_id: int, body: PlaceNameIn, s: Session = Depends(get_session)):
    """Rename a name on every photo with it (one undoable edit), or merge it into another."""
    from .models import PlaceName

    row = s.get(PlaceName, name_id)
    if row is None:
        raise HTTPException(404, "name not found")
    try:
        batch, other = places.rename(s, row, body.name, merge=body.merge)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if other is not None and batch is None:
        raise HTTPException(409, {"merge_into": _place_name_out(s, other).model_dump()})
    s.commit()
    return PlaceNameResult(batch_id=batch, name=_place_name_out(s, other or row))


@router.delete("/place-names/{name_id}")
def delete_place_name(name_id: int, s: Session = Depends(get_session)):
    """Remove a name no photo has any more (undoable)."""
    from .models import PlaceName

    row = s.get(PlaceName, name_id)
    if row is None:
        raise HTTPException(404, "name not found")
    if places.photo_count(s, row):
        raise HTTPException(409, "photos still have this name: rename it, or merge it into another")
    batch = editlog.record(s, [(row, editlog.DELETED, True)], f"remove {row.kind} {row.name!r}")
    s.commit()
    return {"batch_id": batch}


class PlaceOut(BaseModel):
    country: Optional[str]
    state: Optional[str]
    city: Optional[str]
    count: int


@router.get("/places", response_model=list[PlaceOut])
def list_places(s: Session = Depends(get_session)):
    """Every place already used (country, state, city), most used first: suggestions for typing."""
    rows = s.exec(
        select(Photo.country_id, Photo.state_id, Photo.city_id, func.count())
        .where((Photo.country_id != None) | (Photo.state_id != None) | (Photo.city_id != None))  # noqa: E711
        .group_by(Photo.country_id, Photo.state_id, Photo.city_id)
    ).all()
    name = places.names(s)
    return sorted((PlaceOut(country=name.get(c), state=name.get(st), city=name.get(ci), count=n) for c, st, ci, n in rows),
                  key=lambda p: (-p.count, p.country or "", p.state or "", p.city or ""))


@router.get("/event-kinds", response_model=list[EventKindOut])
def event_kinds(s: Session = Depends(get_session)):
    return [EventKindOut(**k.model_dump()) for k in s.exec(select(EventKind).order_by(EventKind.name)).all()]


@router.post("/event-kinds", response_model=EventKindOut)
def add_event_kind(body: EventKindIn, s: Session = Depends(get_session)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "name required")
    if s.exec(select(EventKind).where(EventKind.name == name)).first():
        raise HTTPException(409, "event kind exists")
    k = EventKind(name=name, month=body.month, day=body.day)
    s.add(k)
    s.commit()
    return EventKindOut(**k.model_dump())


@router.get("/event-instances", response_model=list[EventInstanceOut])
def event_instances(kind_id: Optional[int] = None, s: Session = Depends(get_session)):
    counts: Counter[int] = Counter(e for ids in s.exec(select(Photo.event_ids)).all() for e in (ids or []))
    q = select(EventInstance).order_by(EventInstance.year, EventInstance.label)
    if kind_id is not None:
        q = q.where(EventInstance.kind_id == kind_id)
    return [
        EventInstanceOut(id=i.id, kind_id=i.kind_id, label=i.label, year=i.year, count=counts.get(i.id, 0))
        for i in s.exec(q).all()
    ]


# --- jobs & stats ----------------------------------------------------------------


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(limit: int = 30, s: Session = Depends(get_session)):
    return [JobOut(**j.model_dump()) for j in s.exec(select(Job).order_by(Job.id.desc()).limit(limit)).all()]


class JobState(BaseModel):
    id: int
    state: str


@router.get("/jobs/states", response_model=list[JobState])
def job_states(limit: int = 30, s: Session = Depends(get_session)):
    """Just each recent job's id and state: what the apps poll every few seconds to notice a job
    finishing (and the Mac going away), a few hundred bytes instead of the full job list."""
    return [JobState(id=j.id, state=j.state) for j in s.exec(select(Job).order_by(Job.id.desc()).limit(limit)).all()]


@router.post("/jobs", response_model=JobOut)
def start_job(body: JobIn):
    job = jobs.enqueue(body.type, body.params)
    return JobOut(**job.model_dump())


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int):
    jobs.request_cancel(job_id)
    return {"ok": True}


@router.get("/claude/estimate", response_model=ClaudeEstimate)
def claude_estimate(scope: Literal["unread", "all"] = "unread"):
    from .vision import cost_estimate

    return ClaudeEstimate(**cost_estimate(scope))


@router.get("/stats", response_model=Stats)
def stats(s: Session = Depends(get_session)):
    live = select(Photo).where(Photo.missing == False)  # noqa: E712

    def count(q) -> int:
        return s.exec(select(func.count()).select_from(q.subquery())).one()

    return Stats(
        photos=count(live),
        reviewed=count(live.where(Photo.t_year != None)),  # noqa: E711
        inferred=count(live.where(Photo.t_year == None, Photo.i_year != None)),  # noqa: E711
        untagged=count(live.where(Photo.t_year == None, Photo.i_year == None)),  # noqa: E711
        with_back=count(live.where(Photo.back_sha256 != None)),  # noqa: E711
        duplicate_groups=s.exec(
            select(func.count(func.distinct(Photo.dup_group_id))).where(Photo.missing == False)  # noqa: E712
        ).one(),
        albums=s.exec(select(func.count()).select_from(Album).where(Album.missing == False)).one(),  # noqa: E712
    )


class ExportSelectionIn(BaseModel):
    photo_ids: list[int] = Field(min_length=1, max_length=50000)


class ExportCopyOut(BaseModel):
    photo_id: int
    path: str  # folder and file name for the copy, e.g. "1985/1985-06-01_0000_Album_IMG_1.jpg"


class ExportSkipOut(BaseModel):
    photo_id: int
    name: str = ""  # the original's file name, "" when the photo is gone
    reason: str


class ExportSelectionOut(BaseModel):
    token: str
    files: list[ExportCopyOut]
    skipped: list[ExportSkipOut]


@router.post("/export/selections", response_model=ExportSelectionOut)
def start_export_selection(body: ExportSelectionIn):
    from . import export_selection

    started = export_selection.start(body.photo_ids)
    return ExportSelectionOut(
        token=started.token,
        files=[ExportCopyOut(**f) for f in started.files],
        skipped=[ExportSkipOut(**k) for k in started.skipped],
    )


@router.get("/export/selections/{token}/photos/{photo_id}")
def export_selection_copy(token: str, photo_id: int):
    from . import export_selection

    try:
        path = export_selection.copy(token, photo_id)
    except export_selection.SelectionGone as exc:
        raise HTTPException(404, "this export has expired or was not found; start it again") from exc
    return FileResponse(path, filename=path.name, background=BackgroundTask(export_selection.discard, path))


@router.get("/export/selections/{token}/zip")
def export_selection_zip(token: str):
    from . import export_selection

    try:
        path = export_selection.zip_all(token)
    except export_selection.SelectionGone as exc:
        raise HTTPException(404, "this export has expired or was not found; start it again") from exc
    return FileResponse(path, filename="shoebox-export.zip", background=BackgroundTask(export_selection.discard, path))
