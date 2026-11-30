"""HTTP API for faces and people."""

from __future__ import annotations

import calendar
from collections import Counter
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import Session, col, select

from . import editlog, family, jobs, people
from .dates import format_partial
from .db import get_session
from .faces import from_blob, rotate_box
from .models import Album, Face, Person, Photo, Relationship

router = APIRouter(prefix="/api")


class FaceOut(BaseModel):
    id: int
    photo_id: int
    photo_sha256: str
    rotation: int
    x: float
    y: float
    w: float
    h: float
    person_id: Optional[int]
    person_name: Optional[str]
    # Set when the face is one of two people, not known which (twins): person OR alt person.
    alt_person_id: Optional[int] = None
    alt_name: Optional[str] = None
    source: str
    ignored: bool
    est_age: Optional[float]
    cluster_id: Optional[int]
    year_label: str
    suggested_person_id: Optional[int]
    suggested_name: Optional[str]
    # "Ana or Ben?": matching couldn't tell two known twins apart.
    suggested_alt_person_id: Optional[int] = None
    suggested_alt_name: Optional[str] = None
    confidence: Optional[float]


class Suggestion(BaseModel):
    person_id: int
    name: str
    similarity: float


class ClusterOut(BaseModel):
    cluster_id: int
    size: int
    # Every member, including ones past `faces`: naming acts on exactly these, since
    # cluster ids are renumbered whenever faces are grouped again.
    member_ids: list[int]
    faces: list[FaceOut]
    suggestion: Optional[Suggestion]


class PersonIn(BaseModel):
    name: Optional[str] = None
    birth_year: Optional[int] = None
    # Send a field (even as null) to change it; leave it out to keep it.
    birth_month: Optional[int] = None
    birth_day: Optional[int] = None
    maiden_name: Optional[str] = None
    notes: Optional[str] = None
    kind: Optional[Literal["person", "pet"]] = None


class PersonOut(BaseModel):
    id: int
    name: str
    birth_year: Optional[int]
    birth_month: Optional[int]
    birth_day: Optional[int]
    maiden_name: Optional[str]
    notes: Optional[str]
    kind: Literal["person", "pet"]
    face_count: int
    auto_count: int
    # Photos they're in: what "Show photos" opens. Fewer than face_count when they're named on two
    # faces of one photo (double_photo_ids: usually a mistake, e.g. both twins named the same).
    photo_count: int = 0
    double_photo_ids: list[int] = []
    # People this one has been paired with on a "one of two" face (twins): "A or B" is then
    # offered wherever A is suggested or typed.
    twin_ids: list[int] = []
    cover_face_id: Optional[int]
    first_year: Optional[int]
    last_year: Optional[int]


class AssignIn(BaseModel):
    face_ids: list[int]
    person_id: Optional[int] = None
    name: Optional[str] = None  # creates the person if needed
    # "Or" a second person: one of the two, not known which (twins). Id, or a name (created if needed).
    alt_person_id: Optional[int] = None
    alt_name: Optional[str] = None


class IgnoreIn(BaseModel):
    face_ids: list[int]
    ignored: bool = True


class DrawIn(BaseModel):
    x: float
    y: float
    w: float
    h: float
    person_id: Optional[int] = None
    name: Optional[str] = None


class MergeIn(BaseModel):
    into_id: int


class FaceIds(BaseModel):
    face_ids: list[int]


class ReviewGroup(BaseModel):
    person_id: int
    name: str
    faces: list[FaceOut]
    # The 5-year bracket these faces fall in: the person's age (age_lo..age_lo+4) when they have a
    # birth year, else the photos' years (year_lo..year_lo+4); both None for undated photos.
    age_lo: Optional[int] = None
    year_lo: Optional[int] = None
    person_total: int  # this person's faces to check across all brackets


class BatchOut(BaseModel):
    batch_id: Optional[str]
    person: Optional[PersonOut] = None


def _year_label(p: Photo) -> str:
    if p.t_year is not None:
        return format_partial(p.t_year, p.t_month, p.t_day, p.t_precision, p.t_min, p.t_max, p.t_months)
    if p.i_year is not None:
        return "≈" + format_partial(p.i_year, p.i_month, None, p.i_precision, p.i_min, p.i_max)
    return ""


def face_out(f: Face, p: Photo, names: dict[int, str]) -> FaceOut:
    x, y, w, h = rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation)
    return FaceOut(
        id=f.id, photo_id=p.id, photo_sha256=p.sha256, rotation=p.rotation, x=x, y=y, w=w, h=h,
        person_id=f.person_id, person_name=names.get(f.person_id) if f.person_id else None,
        alt_person_id=f.alt_person_id, alt_name=names.get(f.alt_person_id) if f.alt_person_id else None,
        source=f.source, ignored=f.ignored, est_age=f.est_age, cluster_id=f.cluster_id, year_label=_year_label(p),
        suggested_person_id=f.suggested_person_id,
        suggested_name=names.get(f.suggested_person_id) if f.suggested_person_id else None,
        suggested_alt_person_id=f.suggested_alt_person_id,
        suggested_alt_name=names.get(f.suggested_alt_person_id) if f.suggested_alt_person_id else None,
        confidence=f.confidence,
    )


def _names(s: Session) -> dict[int, str]:
    return {p.id: p.name for p in s.exec(select(Person)).all()}


def _faces_out(s: Session, faces: list[Face]) -> list[FaceOut]:
    names = _names(s)
    photos = {p.id: p for p in s.exec(select(Photo).where(col(Photo.id).in_({f.photo_id for f in faces}))).all()}
    return [face_out(f, photos[f.photo_id], names) for f in faces if f.photo_id in photos]


def _person_out(s: Session, person: Person) -> PersonOut:
    faces = s.exec(select(Face).where((Face.person_id == person.id) | (Face.alt_person_id == person.id))).all()
    # Their photos, as their page lists them (a twin's: only faces confirmed as them).
    own = set(s.exec(select(Face.photo_id).where(people.faces_of(s, person.id))).all())
    # Only photos still in the folder, as in the grid.
    photos = s.exec(select(Photo).where(col(Photo.id).in_({f.photo_id for f in faces}), Photo.missing == False)).all()  # noqa: E712
    live = {p.id for p in photos}
    faces = [f for f in faces if f.photo_id in live]
    per_photo = Counter(f.photo_id for f in faces)
    years = sorted(y for p in photos if (y := p.t_year if p.t_year is not None else p.i_year) is not None)
    # The cover is a face known to be them, not a "one of two" (it may be their twin).
    cover = max(faces, key=lambda f: (f.alt_person_id is None, f.source != "auto", f.w * f.h), default=None)
    return PersonOut(
        id=person.id, name=person.name, birth_year=person.birth_year,
        birth_month=person.birth_month, birth_day=person.birth_day, maiden_name=person.maiden_name, notes=person.notes, kind=person.kind or "person",
        face_count=len(faces),
        auto_count=sum(f.source == "auto" for f in faces),
        photo_count=len(own & live),
        double_photo_ids=sorted(pid for pid, n in per_photo.items() if n > 1),
        twin_ids=sorted({f.alt_person_id if f.person_id == person.id else f.person_id
                         for f in faces if f.alt_person_id and not f.ignored}),
        cover_face_id=cover.id if cover else None, first_year=years[0] if years else None,
        last_year=years[-1] if years else None,
    )


# --- people ------------------------------------------------------------------------


class TwinPairOut(BaseModel):
    """Twins as one entry, "Ana or Ben": the photos where it isn't known which of the two it is."""
    person_id: int
    alt_person_id: int
    name: str
    photo_count: int
    cover_face_id: Optional[int]
    first_year: Optional[int]
    last_year: Optional[int]


@router.get("/twin-pairs", response_model=list[TwinPairOut])
def twin_pairs(s: Session = Depends(get_session)):
    """Each pair of twins with "one of two" faces, named in one order ("Ana or Ben")."""
    out = []
    for a, b in people.twin_pairs(s):
        pa, pb = s.get(Person, a), s.get(Person, b)
        if pa is None or pb is None:
            continue
        first, second = sorted((pa, pb), key=lambda p: people.name_order(p.name))
        faces = s.exec(select(Face).where(people.pair_faces(a, b))).all()
        photos = s.exec(select(Photo).where(col(Photo.id).in_({f.photo_id for f in faces}), Photo.missing == False)).all()  # noqa: E712
        live = {p.id for p in photos}
        years = sorted(y for p in photos if (y := p.t_year if p.t_year is not None else p.i_year) is not None)
        cover = max((f for f in faces if f.photo_id in live), key=lambda f: f.w * f.h, default=None)
        if not live:
            continue
        out.append(TwinPairOut(
            person_id=first.id, alt_person_id=second.id, name=f"{first.name} or {second.name}", photo_count=len(live),
            cover_face_id=cover.id if cover else None, first_year=years[0] if years else None,
            last_year=years[-1] if years else None,
        ))
    return out


@router.get("/people", response_model=list[PersonOut])
def list_people(s: Session = Depends(get_session)):
    return sorted((_person_out(s, p) for p in s.exec(select(Person)).all()), key=lambda p: (-p.face_count, p.name))


@router.post("/people", response_model=PersonOut)
def create_person(body: PersonIn, s: Session = Depends(get_session)):
    if not body.name or not body.name.strip():
        raise HTTPException(422, "name required")
    person, changes = people.person_for_name(s, body.name)
    if body.birth_year is not None:
        changes.append((person, "birth_year", body.birth_year))
    editlog.record(s, changes, f"add {person.name}")
    s.commit()
    return _person_out(s, person)


def _check_birthday(year: Optional[int], month: Optional[int], day: Optional[int]) -> None:
    """A birthday can be any of year, month + day, or all three; the day has to be in the month."""
    if month is not None and not 1 <= month <= 12:
        raise HTTPException(422, "birth month out of range")
    if day is not None:
        if month is None:
            raise HTTPException(422, "a birth day needs a month")
        # Feb 29 is fine when the year isn't known (2000 was a leap year).
        last = calendar.monthrange(year if year is not None else 2000, month)[1]
        if not 1 <= day <= last:
            raise HTTPException(422, f"{calendar.month_name[month]} has {last} days")


@router.patch("/people/{person_id}", response_model=PersonOut)
def update_person(person_id: int, body: PersonIn, s: Session = Depends(get_session)):
    person = s.get(Person, person_id)
    if person is None:
        raise HTTPException(404, "person not found")
    changes = []
    if body.name is not None and body.name.strip() and body.name.strip() != person.name:
        taken = select(Person).where(func.lower(Person.name) == body.name.strip().lower(), Person.id != person.id)
        if s.exec(taken).first():
            raise HTTPException(409, f"{body.name.strip()} already exists; merge instead")
        changes.append((person, "name", body.name.strip()))
    if "birth_year" in body.model_fields_set:
        if body.birth_year is not None and not 1850 <= body.birth_year <= 2100:
            raise HTTPException(422, "birth year out of range")
        changes.append((person, "birth_year", body.birth_year))
    birthday = {f: getattr(body, f) if f in body.model_fields_set else getattr(person, f)
                for f in ("birth_year", "birth_month", "birth_day")}
    _check_birthday(birthday["birth_year"], birthday["birth_month"], birthday["birth_day"])
    for f in ("birth_month", "birth_day"):
        if f in body.model_fields_set:
            changes.append((person, f, getattr(body, f)))
    if "maiden_name" in body.model_fields_set:
        changes.append((person, "maiden_name", " ".join((body.maiden_name or "").split()) or None))
    if "notes" in body.model_fields_set:
        changes.append((person, "notes", body.notes))
    if body.kind is not None:
        changes.append((person, "kind", body.kind))
    editlog.record(s, changes, f"edit {person.name}")
    s.commit()
    if "birth_year" in body.model_fields_set or body.kind is not None:
        jobs.enqueue("estimate")  # ages date this person's photos (pets' don't)
    return _person_out(s, person)


@router.post("/people/{person_id}/merge", response_model=BatchOut)
def merge_person(person_id: int, body: MergeIn, s: Session = Depends(get_session)):
    if person_id == body.into_id or not s.get(Person, person_id) or not s.get(Person, body.into_id):
        raise HTTPException(422, "pick two different people")
    batch = people.merge_people(s, person_id, body.into_id)
    s.commit()
    jobs.enqueue("estimate")
    return BatchOut(batch_id=batch, person=_person_out(s, s.get(Person, body.into_id)))


@router.get("/people/{person_id}/faces", response_model=list[FaceOut])
def person_faces(person_id: int, s: Session = Depends(get_session)):
    faces = list(s.exec(select(Face).where((Face.person_id == person_id) | (Face.alt_person_id == person_id))).all())
    # Only photos still in the folder, as in the grid that "Show photos" opens.
    photos = {p.id: p for p in s.exec(select(Photo).where(col(Photo.id).in_({f.photo_id for f in faces}), Photo.missing == False)).all()}  # noqa: E712
    faces = [f for f in faces if f.photo_id in photos]
    out = _faces_out(s, faces)
    albums = {a.id: a.sort_order for a in s.exec(select(Album)).all()}

    def key(fo: FaceOut):
        p = photos[fo.photo_id]
        y = p.t_year if p.t_year is not None else p.i_year
        return (y is None, y or 0, albums.get(p.album_id, 0), p.album_index)

    return sorted(out, key=key)


# --- clusters & faces ---------------------------------------------------------------


@router.get("/clusters", response_model=list[ClusterOut])
def list_clusters(per_cluster: int = 80, singles: bool = False, s: Session = Depends(get_session)):
    q = select(Face).where(Face.person_id == None, Face.ignored == False)  # noqa: E711,E712
    q = q.where(Face.cluster_id == None) if singles else q.where(Face.cluster_id != None)  # noqa: E711
    faces = list(s.exec(q).all())
    groups: dict[int, list[Face]] = {}
    for f in faces:
        groups.setdefault(f.cluster_id or 0, []).append(f)
    centroids = people.person_centroids(s)
    names = _names(s)
    photos = {p.id: p for p in s.exec(select(Photo).where(col(Photo.id).in_({f.photo_id for f in faces}))).all()}

    def era(f: Face):  # oldest first, so a sibling or a different era stands out in the row
        p = photos.get(f.photo_id)
        y = (p.t_year if p.t_year is not None else p.i_year) if p else None
        return (y is None, y or 0, p.album_id if p else 0, p.album_index if p else 0)

    out = []
    for cid, members in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        members.sort(key=era)
        sug = None
        if cid:
            embs = [from_blob(f.embedding) for f in members if f.embedding]
            if (hit := people.suggest(embs, centroids)) is not None:
                sug = Suggestion(person_id=hit[0], name=names[hit[0]], similarity=round(hit[1], 3))
        out.append(ClusterOut(cluster_id=cid, size=len(members), member_ids=[f.id for f in members],
                              faces=_faces_out(s, members[: (len(members) if singles else per_cluster)]), suggestion=sug))
    return out


@router.get("/clusters/{cluster_id}/faces", response_model=list[FaceOut])
def cluster_faces(cluster_id: int, s: Session = Depends(get_session)):
    faces = s.exec(
        select(Face).where(Face.cluster_id == cluster_id, Face.person_id == None, Face.ignored == False)  # noqa: E711,E712
    ).all()
    return _faces_out(s, list(faces))


@router.get("/photos/{photo_id}/faces", response_model=list[FaceOut])
def photo_faces(photo_id: int, s: Session = Depends(get_session)):
    return _faces_out(s, list(s.exec(select(Face).where(Face.photo_id == photo_id)).all()))


@router.post("/faces/assign", response_model=BatchOut)
def assign_faces(body: AssignIn, s: Session = Depends(get_session)):
    person_id, new_person = body.person_id, []
    if body.name and body.name.strip():
        person, new_person = people.person_for_name(s, body.name)
        person_id = person.id
    elif person_id is not None and s.get(Person, person_id) is None:
        raise HTTPException(404, "person not found")
    alt_id = body.alt_person_id
    if body.alt_name and body.alt_name.strip():
        alt, created = people.person_for_name(s, body.alt_name)
        alt_id, new_person = alt.id, new_person + created
    elif alt_id is not None and s.get(Person, alt_id) is None:
        raise HTTPException(404, "person not found")
    if alt_id is not None and (person_id is None or alt_id == person_id):
        raise HTTPException(422, "the second person must be someone other than the first")
    batch = people.assign(s, body.face_ids, person_id, extra=new_person, alt_person_id=alt_id)
    s.commit()
    jobs.enqueue("estimate")
    return BatchOut(batch_id=batch, person=_person_out(s, s.get(Person, person_id)) if person_id else None)


@router.post("/faces/ignore", response_model=BatchOut)
def ignore_faces(body: IgnoreIn, s: Session = Depends(get_session)):
    batch = people.set_ignored(s, body.face_ids, body.ignored)
    s.commit()
    jobs.enqueue("estimate")
    return BatchOut(batch_id=batch)


@router.post("/faces/accept", response_model=BatchOut)
def accept_faces(body: FaceIds, s: Session = Depends(get_session)):
    batch = people.accept(s, body.face_ids)
    s.commit()
    jobs.enqueue("estimate")
    return BatchOut(batch_id=batch)


class RejectIn(FaceIds):
    # Which person they're not, for one-of-two faces (twins): "not Ana" leaves Ben. Omitted: neither.
    person_id: Optional[int] = None


@router.post("/faces/reject", response_model=BatchOut)
def reject_faces(body: RejectIn, s: Session = Depends(get_session)):
    batch = people.reject(s, body.face_ids, body.person_id)
    s.commit()
    jobs.enqueue("estimate")
    return BatchOut(batch_id=batch)


@router.get("/faces/review", response_model=list[ReviewGroup])
def review_faces(s: Session = Depends(get_session)):
    """Automatic names and suggestions waiting for a yes/no, grouped by person."""
    faces = list(s.exec(
        select(Face).where(
            Face.ignored == False,  # noqa: E712
            ((Face.source == "auto") & (Face.person_id != None)) | (Face.suggested_person_id != None),  # noqa: E711
        )
    ).all())
    names = _names(s)
    persons = {p.id: p for p in s.exec(select(Person)).all()}
    photos = {p.id: p for p in s.exec(select(Photo).where(col(Photo.id).in_({f.photo_id for f in faces}))).all()}
    by_person: dict[int, list[Face]] = {}
    for f in faces:
        by_person.setdefault(f.person_id or f.suggested_person_id, []).append(f)
    out = []
    # People with the most to check first; within a person, by age (or by year without a birth
    # year), youngest or earliest first, undated photos last.
    for pid, members in sorted(by_person.items(), key=lambda kv: -len(kv[1])):
        brackets: dict[tuple[int, Optional[int]], list[Face]] = {}
        for f in members:
            photo = photos.get(f.photo_id)
            age = people.known_age(photo, persons.get(pid))
            year = people.photo_year(photo)
            key = (0, age // 5 * 5) if age is not None else (1, year // 5 * 5) if year is not None else (2, None)
            brackets.setdefault(key, []).append(f)
        for kind, lo in sorted(brackets, key=lambda k: (k[0], k[1] or 0)):
            group = sorted(brackets[(kind, lo)], key=lambda f: -(f.confidence or 0))
            out.append(ReviewGroup(
                person_id=pid, name=names[pid], faces=_faces_out(s, group), person_total=len(members),
                age_lo=lo if kind == 0 else None, year_lo=lo if kind == 1 else None,
            ))
    return out


@router.post("/runs/{run_id}/revert", response_model=BatchOut)
def revert_run(run_id: str, s: Session = Depends(get_session)):
    try:
        batch = people.revert_run(s, run_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    s.commit()
    return BatchOut(batch_id=batch)


class ScanIn(BaseModel):
    level: int = Field(3, ge=1, le=5)  # 1 = the normal pass ... 5 = most aggressive


class ScanOut(BaseModel):
    found: int
    added: int
    updated: int
    rotated: bool  # the photo was rotated during the scan, so nothing was saved


@router.post("/photos/{photo_id}/scan-faces", response_model=ScanOut)
def scan_faces(photo_id: int, body: ScanIn):
    """Run face detection on this one photo now. Adds faces it finds; never removes or renames any."""
    try:
        result = people.scan_photo(photo_id, body.level)
    except LookupError:
        raise HTTPException(404, "photo not found")
    except FileNotFoundError:
        raise HTTPException(409, "the photo's file is missing")
    if result["added"] or result["updated"]:
        jobs.enqueue("faces")  # estimates the new faces' ages, then regroups and re-suggests names
    return ScanOut(**result)


@router.post("/photos/{photo_id}/faces", response_model=FaceOut)
def draw_face(photo_id: int, body: DrawIn, s: Session = Depends(get_session)):
    p = s.get(Photo, photo_id)
    if p is None:
        raise HTTPException(404, "photo not found")
    if not (0 <= body.x < 1 and 0 <= body.y < 1 and 0 < body.w <= 1 and 0 < body.h <= 1):
        raise HTTPException(422, "box must be inside the photo")
    person_id, changes = body.person_id, []
    if body.name and body.name.strip():
        person, changes = people.person_for_name(s, body.name)
        person_id = person.id
    f = Face(photo_id=p.id, x=body.x, y=body.y, w=body.w, h=body.h, frame_rotation=p.rotation,
             source="drawn", person_id=person_id)
    editlog.record(s, [*changes, (f, editlog.CREATED, True)], "draw a face")
    s.commit()
    jobs.enqueue("faces")  # computes its embedding in the worker, then re-infers
    return face_out(f, p, _names(s))


@router.delete("/faces/{face_id}")
def delete_face(face_id: int, s: Session = Depends(get_session)):
    """Drawn faces can be deleted; detected ones are ignored instead (so re-detection won't bring them back)."""
    f = s.get(Face, face_id)
    if f is None:
        raise HTTPException(404, "face not found")
    if f.source == "drawn":
        editlog.record(s, [(f, editlog.DELETED, True)], "delete a drawn face")
        s.commit()
        return {"deleted": True}
    people.set_ignored(s, [face_id], True)
    s.commit()
    return {"deleted": False, "ignored": True}


@router.get("/face/{face_id}.jpg")
def face_image(face_id: int, s: Session = Depends(get_session)):
    f = s.get(Face, face_id)
    if f is None:
        raise HTTPException(404, "face not found")
    path = people.face_crop(f, s.get(Photo, f.photo_id))
    # Face ids repeat across collections: the URL carries the collection, and caches key on the cookie.
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600", "Vary": "Cookie"})


@router.get("/faces/stats")
def face_stats(s: Session = Depends(get_session)):
    def n(q) -> int:
        return s.exec(select(func.count()).select_from(q.subquery())).one()

    live = select(Face)
    return {
        "faces": n(live),
        "named": n(live.where(Face.person_id != None)),  # noqa: E711
        "ignored": n(live.where(Face.ignored == True)),  # noqa: E712
        "unnamed_in_clusters": n(live.where(Face.person_id == None, Face.ignored == False, Face.cluster_id != None)),  # noqa: E711,E712
        "unnamed_single": n(live.where(Face.person_id == None, Face.ignored == False, Face.cluster_id == None)),  # noqa: E711,E712
        "to_review": n(live.where(Face.ignored == False, ((Face.source == "auto") & (Face.person_id != None)) | (Face.suggested_person_id != None))),  # noqa: E711,E712
        "people": n(select(Person)),
    }


# --- family ---------------------------------------------------------------------


class RelativeOut(BaseModel):
    person_id: int
    name: str
    cover_face_id: Optional[int]
    relation: str  # "Parent", "Sibling (half or full)", "Great-grandparent", "Aunt or uncle", …
    # Set when someone stated it (remove it with DELETE /relationships/{id}); None when worked out.
    relationship_id: Optional[int]
    via_name: Optional[str]  # who a worked-out relation comes through: "via Owen"
    # A worked-out relation can be confirmed (stated) as one of these: POST it as `relation`.
    # Two for "Sibling (half or full)"; none for one already stated or too many generations back.
    confirm: list[str]


class FamilyIn(BaseModel):
    relation: family.Relation  # what the other person is to this one
    other_id: Optional[int] = None
    name: Optional[str] = None  # someone not in Shoebox yet: added


class FamilyOut(BaseModel):
    batch_id: Optional[str] = None
    relatives: list[RelativeOut]


def _family_out(s: Session, person_id: int, batch_id: Optional[str] = None) -> FamilyOut:
    people_by_id = {p.id: p for p in s.exec(select(Person)).all()}
    covers = {}
    for f in s.exec(select(Face).where(Face.person_id != None, Face.alt_person_id == None, Face.ignored == False)).all():  # noqa: E711,E712
        best = covers.get(f.person_id)
        if best is None or (f.source != "auto", f.w * f.h) > (best.source != "auto", best.w * best.h):
            covers[f.person_id] = f
    rels = family.relatives(family.load(s), person_id)
    return FamilyOut(batch_id=batch_id, relatives=[
        RelativeOut(
            person_id=r.person_id, name=people_by_id[r.person_id].name,
            cover_face_id=covers[r.person_id].id if r.person_id in covers else None,
            relation=r.relation, relationship_id=r.relationship_id,
            via_name=people_by_id[r.via].name if r.via in people_by_id else None,
            confirm=r.confirm,
        )
        for r in rels if r.person_id in people_by_id
    ])


@router.get("/people/{person_id}/family", response_model=FamilyOut)
def person_family(person_id: int, s: Session = Depends(get_session)):
    """Everyone related to this person, closest first: what people stated (either way round) and
    what follows for certain from it (family.py)."""
    if s.get(Person, person_id) is None:
        raise HTTPException(404, "person not found")
    return _family_out(s, person_id)


@router.post("/people/{person_id}/family", response_model=FamilyOut)
def add_relative(person_id: int, body: FamilyIn, s: Session = Depends(get_session)):
    """State that someone (an existing person, or a new name) is this person's parent, child,
    spouse, sibling or half-sibling. 409 if the family can't be like that, saying why."""
    if s.get(Person, person_id) is None:
        raise HTTPException(404, "person not found")
    changes = []
    if body.other_id is not None:
        other = s.get(Person, body.other_id)
        if other is None:
            raise HTTPException(404, "person not found")
    elif body.name and body.name.strip():
        other, changes = people.person_for_name(s, body.name)
    else:
        raise HTTPException(422, "pick someone")
    try:
        batch = family.add(s, person_id, other.id, body.relation, also=changes)
    except family.FamilyConflict as exc:
        s.rollback()
        raise HTTPException(409, family.conflict_text(s, exc))
    except ValueError as exc:
        s.rollback()
        raise HTTPException(409, str(exc))
    s.commit()
    return _family_out(s, person_id, batch)


@router.delete("/relationships/{relationship_id}", response_model=BatchOut)
def remove_relationship(relationship_id: int, s: Session = Depends(get_session)):
    row = s.get(Relationship, relationship_id)
    if row is None:
        raise HTTPException(404, "relationship not found")
    batch = family.remove(s, row)
    s.commit()
    return BatchOut(batch_id=batch)
