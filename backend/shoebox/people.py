"""Faces in the database: detection job, clustering, naming, crops.

Detection merges with what's already there: a new detection overlapping (IoU >= 0.5)
an existing face updates that face's box/embedding but keeps its person, ignore
flag and source, so re-running never loses a name.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
from PIL import Image
from sqlalchemy import func
from sqlmodel import Session, select

from . import editlog
from .config import get_settings
from .db import session_scope, update_if
from .faces import DETECTOR_VERSION, DetectedFace, from_blob, iou, rotate_box, to_blob
from .images import open_display, save_jpeg
from .jobs_ctx import NULL_CTX, JobContext
from .models import Face, Person, Photo

log = logging.getLogger(__name__)

FACES_VERSION = 1
# Source of a face whose automatic name the user reverted: it only gets suggestions from now on.
REVERTED = "reverted"
MATCH_IOU = 0.5
# Complete linkage: every pair of faces in a group is within this cosine distance.
# Measured on a real ~1,900-photo collection: 0.6 keeps young siblings mostly apart (largest group
# ~40) at the cost of more, smaller groups; the same person across eras ends up in
# several groups, which naming them the same person merges.
CLUSTER_METHOD = "complete"
CLUSTER_DISTANCE = 0.6
SUGGEST_MIN_SIMILARITY = 0.35
DETECT_EDGE = 1600


def _display_rgb(p: Photo) -> np.ndarray:
    img = open_display(get_settings().photos_root / p.rel_path, p.rotation, max_size=DETECT_EDGE)
    return np.asarray(img.convert("RGB"))


def merge_detections(s: Session, p: Photo, found: list[DetectedFace], run_id: str, drop_unmatched: bool = True) -> dict:
    """Reconcile fresh detections with the photo's existing faces. With ``drop_unmatched=False``
    (a scan a person ran on one photo) existing faces the scan didn't find are all kept."""
    existing = list(s.exec(select(Face).where(Face.photo_id == p.id)).all())
    used: set[int] = set()
    added = updated = 0
    for d in found:
        box = (d.x, d.y, d.w, d.h)
        best, best_iou = None, MATCH_IOU
        for f in existing:
            if f.id in used:
                continue
            o = iou(rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation), box)
            if o >= best_iou:
                best, best_iou = f, o
        if best is not None:
            used.add(best.id)
            best.x, best.y, best.w, best.h, best.frame_rotation = *box, p.rotation
            best.embedding, best.det_score, best.est_age, best.detector_ver = to_blob(d.embedding), d.det_score, d.age, DETECTOR_VERSION
            best.age_ver = 0  # the box moved: estimate its age again
            s.add(best)
            updated += 1
        else:
            s.add(Face(photo_id=p.id, x=d.x, y=d.y, w=d.w, h=d.h, frame_rotation=p.rotation,
                       embedding=to_blob(d.embedding), det_score=d.det_score, est_age=d.age,
                       detector_ver=DETECTOR_VERSION, source="auto", run_id=run_id))
            added += 1
    # Unnamed auto faces the detector no longer finds are dropped; anything a person touched stays.
    removed = 0
    for f in existing if drop_unmatched else []:
        if f.id not in used and f.source == "auto" and f.person_id is None and not f.ignored:
            s.delete(f)
            removed += 1
    return {"added": added, "updated": updated, "removed": removed}


def run_faces(ctx: JobContext = NULL_CTX, detector=None) -> dict:
    from .faces import detect

    detector = detector or detect
    run_id = f"faces-{int(time.time())}"
    with session_scope() as s:
        ids = s.exec(
            select(Photo.id).where(Photo.missing == False, Photo.faces_model_ver < FACES_VERSION)  # noqa: E712
        ).all()
    totals = {"photos": len(ids), "faces_added": 0, "faces_updated": 0, "failed": 0}
    started = time.monotonic()
    for i, pid in enumerate(ids):
        ctx.check_cancel()
        if i % 5 == 0:
            rate = i / max(time.monotonic() - started, 1e-6)
            ctx.progress(i, len(ids), f"detecting faces ({rate:.1f} photos/s)")
        with session_scope() as s:
            p = s.get(Photo, pid)
        try:
            found = detector(_display_rgb(p))
        except Exception as exc:
            log.warning("face detection failed for %s: %s", p.rel_path, exc)
            totals["failed"] += 1
            found = None
        with session_scope() as s:
            # Rotated while detecting: the rotate reset this photo's marker and queued another run.
            if not update_if(s, Photo, pid, Photo.rotation == p.rotation, faces_model_ver=FACES_VERSION):
                continue
            if found is not None:
                result = merge_detections(s, s.get(Photo, pid), found, run_id)
                totals["faces_added"] += result["added"]
                totals["faces_updated"] += result["updated"]
    elapsed = time.monotonic() - started
    totals["seconds"] = round(elapsed, 1)
    totals["seconds_per_photo"] = round(elapsed / max(len(ids), 1), 3)
    return totals


def run_deep_faces(ctx: JobContext = NULL_CTX, detector=None) -> dict:
    """Rescan, with the more aggressive detector, every photo the normal pass found no faces in.

    Only photos already through the normal pass and with no face boxes at all (found, drawn or
    ignored) are scanned. New boxes are ordinary unnamed faces tagged with this run's id."""
    from .faces import DEEP_LEVEL, SENSITIVITY, detect_deep

    detector = detector or detect_deep
    run_id = f"faces-deep-{int(time.time())}"
    with session_scope() as s:
        has_faces = select(Face.photo_id).distinct()
        ids = s.exec(
            select(Photo.id).where(
                Photo.missing == False, Photo.faces_model_ver >= FACES_VERSION, Photo.id.not_in(has_faces)  # noqa: E712
            )
        ).all()
    totals = {"photos": len(ids), "photos_with_faces": 0, "faces_added": 0, "failed": 0, "run_id": run_id}
    started = time.monotonic()
    for i, pid in enumerate(ids):
        ctx.check_cancel()
        if i % 5 == 0:
            ctx.progress(i, len(ids), "deep scan for faces")
        with session_scope() as s:
            p = s.get(Photo, pid)
        try:
            img = open_display(get_settings().photos_root / p.rel_path, p.rotation, max_size=SENSITIVITY[DEEP_LEVEL].max_edge)
            found = detector(np.asarray(img.convert("RGB")))
        except Exception as exc:
            log.warning("deep face scan failed for %s: %s", p.rel_path, exc)
            totals["failed"] += 1
            continue
        if not found:
            continue
        with session_scope() as s:
            now = s.get(Photo, pid)
            if now is None or now.rotation != p.rotation:
                continue  # rotated meanwhile: its boxes would be in the wrong frame
            result = merge_detections(s, now, found, run_id)
        totals["faces_added"] += result["added"]
        totals["photos_with_faces"] += result["added"] > 0
    elapsed = time.monotonic() - started
    totals["seconds"] = round(elapsed, 1)
    totals["seconds_per_photo"] = round(elapsed / max(len(ids), 1), 3)
    return totals


def scan_photo(photo_id: int, level: int, detector=None) -> dict:
    """Scan one photo for faces at a sensitivity level (1-5), adding any it finds that aren't boxed
    yet. Never removes or renames a face. Detection runs outside any transaction."""
    from .faces import SENSITIVITY, detect_at

    if level not in SENSITIVITY:
        raise ValueError(f"sensitivity must be 1-{max(SENSITIVITY)}, got {level}")
    with session_scope() as s:
        p = s.get(Photo, photo_id)
        if p is None:
            raise LookupError(photo_id)
        rel_path, rotation = p.rel_path, p.rotation
    img = open_display(get_settings().photos_root / rel_path, rotation, max_size=SENSITIVITY[level].max_edge)
    found = (detector or (lambda rgb: detect_at(rgb, level)))(np.asarray(img.convert("RGB")))
    with session_scope() as s:
        p = s.get(Photo, photo_id)
        if p.rotation != rotation:
            return {"found": len(found), "added": 0, "updated": 0, "rotated": True}
        result = merge_detections(s, p, found, f"faces-scan-{int(time.time())}", drop_unmatched=False)
    return {"found": len(found), "added": result["added"], "updated": result["updated"], "rotated": False}


def run_face_ages(ctx: JobContext = NULL_CTX, photo_ids: Optional[Iterable[int]] = None, ager=None) -> dict:
    """Estimate each face's age with the FairFace model (faces.estimate_age), for faces whose age
    was estimated by an older model or not at all. Model work happens outside any transaction; a
    face moved or re-estimated meanwhile is left alone."""
    from .faces import AGE_VERSION, age_model_available, estimate_age

    if ager is None:
        if not age_model_available():
            return {"skipped": "age model not installed"}
        ager = estimate_age
    with session_scope() as s:
        q = select(Face).where(Face.age_ver < AGE_VERSION)
        if photo_ids is not None:
            q = q.where(Face.photo_id.in_(list(photo_ids)))
        by_photo: dict[int, list[Face]] = {}
        for f in s.exec(q).all():
            by_photo.setdefault(f.photo_id, []).append(f)
        photos = {p.id: p for p in s.exec(select(Photo).where(Photo.id.in_(list(by_photo)))).all()}
    totals = {"faces": sum(len(v) for v in by_photo.values()), "estimated": 0, "failed": 0}
    done = 0
    for pid, faces in by_photo.items():
        ctx.check_cancel()
        ctx.progress(done, totals["faces"], "estimating ages")
        p = photos.get(pid)
        if p is None or p.missing:
            continue
        try:
            img = open_display(get_settings().photos_root / p.rel_path, p.rotation, max_size=DETECT_EDGE)
        except Exception as exc:
            log.warning("age estimate: can't open %s: %s", p.rel_path, exc)
            totals["failed"] += len(faces)
            continue
        results = []
        for f in faces:
            try:
                group, age = ager(img, rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation))
            except Exception as exc:
                log.warning("age estimate failed for face %s: %s", f.id, exc)
                totals["failed"] += 1
                continue
            results.append((f, group, age))
        with session_scope() as s:
            for f, group, age in results:
                if update_if(s, Face, f.id, Face.age_ver == f.age_ver, Face.x == f.x, Face.y == f.y,
                             Face.frame_rotation == f.frame_rotation,
                             est_age=round(age, 1), age_group=group, age_ver=AGE_VERSION):
                    totals["estimated"] += 1
        done += len(faces)
    return totals


def run_embed_missing(ctx: JobContext = NULL_CTX, embedder=None) -> dict:
    """Embeddings for faces a person drew (or restored ones the detector hasn't matched)."""
    from .faces import embed_region

    embedder = embedder or embed_region
    with session_scope() as s:
        ids = s.exec(select(Face.id).where(Face.embedding == None)).all()  # noqa: E711
    found = 0
    for i, fid in enumerate(ids):
        ctx.check_cancel()
        ctx.progress(i, len(ids), "embedding drawn faces")
        with session_scope() as s:
            f = s.get(Face, fid)
            p = s.get(Photo, f.photo_id)
            box = rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation)
            d = embedder(_display_rgb(p), box)
            if d is not None:
                f.embedding, f.det_score, f.est_age, f.detector_ver = to_blob(d.embedding), d.det_score, d.age, DETECTOR_VERSION
                found += 1
            else:
                f.detector_ver = "none"  # box kept for export; nothing to embed
                f.embedding = b""
            s.add(f)
    return {"faces": len(ids), "embedded": found}


# --- clustering -------------------------------------------------------------------


def _emb(f: Face) -> Optional[np.ndarray]:
    if not f.embedding:
        return None
    return from_blob(f.embedding)


def run_cluster(ctx: JobContext = NULL_CTX) -> dict:
    """Group unnamed, un-ignored faces so a whole group can be named at once."""
    from scipy.cluster.hierarchy import fcluster, linkage

    with session_scope() as s:
        faces = [
            f for f in s.exec(select(Face).where(Face.person_id == None, Face.ignored == False)).all()  # noqa: E711,E712
            if f.embedding
        ]
        for f in s.exec(select(Face).where(Face.cluster_id != None)).all():  # noqa: E711
            f.cluster_id = None
            s.add(f)
        if len(faces) < 2:
            return {"faces": len(faces), "clusters": 0}
        ctx.progress(0, len(faces), "clustering faces")
        x = np.stack([from_blob(f.embedding) for f in faces])
        x /= np.linalg.norm(x, axis=1, keepdims=True) + 1e-9
        labels = fcluster(linkage(x, method=CLUSTER_METHOD, metric="cosine"), t=CLUSTER_DISTANCE, criterion="distance")
        sizes: dict[int, int] = {}
        for lab in labels:
            sizes[lab] = sizes.get(lab, 0) + 1
        # Stable, readable ids: biggest cluster = 1.
        order = {lab: i + 1 for i, lab in enumerate(sorted(sizes, key=lambda k: -sizes[k]))}
        for f, lab in zip(faces, labels):
            f.cluster_id = order[lab] if sizes[lab] > 1 else None
            s.add(f)
        multi = sum(1 for n in sizes.values() if n > 1)
    return {"faces": len(faces), "clusters": multi, "singletons": sum(1 for n in sizes.values() if n == 1)}


def person_centroids(s: Session) -> dict[int, np.ndarray]:
    sums: dict[int, list[np.ndarray]] = {}
    # Not "one of two" faces: a twin's face would pull the other twin's centre towards it.
    for f in s.exec(select(Face).where(Face.person_id != None, Face.alt_person_id == None, Face.ignored == False)).all():  # noqa: E711,E712
        e = _emb(f)
        if e is not None:
            sums.setdefault(f.person_id, []).append(e)
    out = {}
    for pid, embs in sums.items():
        c = np.mean(embs, axis=0)
        out[pid] = c / (np.linalg.norm(c) + 1e-9)
    return out


def suggest(embs: list[np.ndarray], centroids: dict[int, np.ndarray]) -> Optional[tuple[int, float]]:
    """Best named person for a group of faces (suggestion only, never auto-applied)."""
    if not embs or not centroids:
        return None
    c = np.mean(embs, axis=0)
    c /= np.linalg.norm(c) + 1e-9
    pid, sim = max(((pid, float(c @ v)) for pid, v in centroids.items()), key=lambda t: t[1])
    return (pid, sim) if sim >= SUGGEST_MIN_SIMILARITY else None


# --- naming ---------------------------------------------------------------------------


def get_or_create_person(s: Session, name: str) -> Person:
    name = name.strip()
    person = s.exec(select(Person).where(func.lower(Person.name) == name.lower())).first()  # "grandma" is Grandma
    if person is None:
        person = Person(name=name)
        s.add(person)
        s.flush()
    return person


def person_for_name(s: Session, name: str) -> tuple[Person, list]:
    """The person with this name, plus the edit-log change that adds them if they're new
    (so undoing the naming also removes the person it created)."""
    name = name.strip()
    person = s.exec(select(Person).where(func.lower(Person.name) == name.lower())).first()  # "grandma" is Grandma
    if person is not None:
        return person, []
    person = Person(name=name)
    s.add(person)
    s.flush()
    return person, [(person, editlog.CREATED, True)]


def twin_ids(s: Session, person_id: int) -> set[int]:
    """The people this one is paired with on a live "one of two" face (twins)."""
    rows = s.exec(select(Face.person_id, Face.alt_person_id).where(
        Face.ignored == False, Face.alt_person_id != None,  # noqa: E711,E712
        (Face.person_id == person_id) | (Face.alt_person_id == person_id))).all()
    return {b if a == person_id else a for a, b in rows}


def faces_of(s: Session, person_id: int):
    """Which faces count as this person's (their page, the grid's people filter, their photo count).
    Most people: every face named them, the app's own namings and "one of two" faces included. A
    twin: only faces a person confirmed as them; the "Ana or Ben" faces have their own page."""
    if twin_ids(s, person_id):
        return (Face.person_id == person_id) & (Face.alt_person_id == None) & (Face.source != "auto") & (Face.ignored == False)  # noqa: E711,E712
    return (Face.person_id == person_id) | (Face.alt_person_id == person_id)


def pair_faces(a: int, b: int):
    """The "Ana or Ben" faces of one pair of twins, whichever way round they were named."""
    return (Face.ignored == False) & (  # noqa: E712
        ((Face.person_id == a) & (Face.alt_person_id == b)) | ((Face.person_id == b) & (Face.alt_person_id == a)))


def twin_pairs(s: Session) -> list[tuple[int, int]]:
    """Every pair of twins with a live "one of two" face, each pair once (smaller id first)."""
    rows = s.exec(select(Face.person_id, Face.alt_person_id).where(
        Face.ignored == False, Face.alt_person_id != None, Face.person_id != None).distinct()).all()  # noqa: E711,E712
    return sorted({tuple(sorted((a, b))) for a, b in rows})


def name_order(name: str) -> tuple[str, str]:
    """How the two names of a pair (twins) are ordered: alphabetically, so it's always "Ana or Ben"."""
    return (name.lower(), name)


_TWIN_FIELDS = ("person_id", "alt_person_id", "suggested_person_id", "suggested_alt_person_id", "source", "ignored")


def twin_deductions(s: Session, changes: list[tuple]) -> list[tuple]:
    """What naming these faces tells us about twins elsewhere in the same photos:

    - one person can't be in a photo twice, so once Ana is confirmed on one face, another face
      that's "Ana or Ben" is Ben (and an "Ana or Ben?" suggestion becomes "Ben?");
    - if the app found both twins in a photo and one face is set to "Ana or Ben", the face it
      took for the other twin is just as uncertain, so it becomes "Ana or Ben" too;
    - setting a face to "Ana or Ben" where the twins were both named (Ana here, Ben there) says
      someone isn't sure which is which after all: the other twin's face goes back to "Ana or Ben"
      as well, instead of the first rule turning this one straight back into Ana.

    Works on the photos' faces as they'll be after ``changes``, and returns the extra changes to
    record in the same batch, so one Undo takes back both."""
    touched = {obj.photo_id for obj, field, _ in changes if isinstance(obj, Face)}
    if not touched:
        return []
    faces = list(s.exec(select(Face).where(Face.photo_id.in_(touched))).all())
    state = {f.id: {k: getattr(f, k) for k in _TWIN_FIELDS} for f in faces}
    for obj, field, value in changes:
        if isinstance(obj, Face) and obj.id in state and field in _TWIN_FIELDS:
            state[obj.id][field] = value
    by_id = {f.id: f for f in faces}
    extra: list[tuple] = []

    def put(fid: int, field: str, value) -> None:
        state[fid][field] = value
        extra.append((by_id[fid], field, value))

    # Faces set to "Ana or Ben" by this change: the twin named on another face of the photo is
    # now just as uncertain.
    made_pairs = {obj.id for obj, field, value in changes if isinstance(obj, Face) and field == "alt_person_id" and value}
    for fid in made_pairs:
        st = state.get(fid)
        if not st or st["ignored"] or not (st["person_id"] and st["alt_person_id"]):
            continue
        pair = (st["person_id"], st["alt_person_id"])  # already in "Ana or Ben" order
        for j in state:
            other = state[j]
            if (j != fid and by_id[j].photo_id == by_id[fid].photo_id and not other["ignored"]
                    and other["person_id"] in pair and not other["alt_person_id"] and other["source"] != "auto"):
                put(j, "person_id", pair[0])
                put(j, "alt_person_id", pair[1])

    for _ in range(len(faces)):  # a deduction can settle another face in the photo; stop when none do
        changed = False
        for photo in touched:
            mine = [fid for fid in state if by_id[fid].photo_id == photo and not state[fid]["ignored"]]
            sure = {state[i]["person_id"] for i in mine if state[i]["person_id"] and not state[i]["alt_person_id"]
                    and state[i]["source"] != "auto"}
            for i in mine:
                st = state[i]
                if st["alt_person_id"] and st["person_id"]:
                    pair = {st["person_id"], st["alt_person_id"]}
                    if len(pair & sure) == 1:
                        put(i, "person_id", (pair - sure).pop())
                        put(i, "alt_person_id", None)
                        changed = True
                elif st["person_id"] is None and st["suggested_person_id"] and st["suggested_alt_person_id"]:
                    pair = {st["suggested_person_id"], st["suggested_alt_person_id"]}
                    if len(pair & sure) == 1:
                        put(i, "suggested_person_id", (pair - sure).pop())
                        put(i, "suggested_alt_person_id", None)
                        changed = True
                        continue
                # The app's guess for this face (an automatic name or a suggestion) is one of a pair
                # someone set on another face here, and neither twin is confirmed in the photo:
                # this face is "Ana or Ben" as well.
                if st["alt_person_id"] or (st["person_id"] and st["source"] != "auto"):
                    continue
                guess = {st["person_id"], st["suggested_person_id"], st["suggested_alt_person_id"]} - {None}
                for j in mine:
                    other = state[j]
                    if j == i or not (other["alt_person_id"] and other["person_id"]) or other["source"] == "auto":
                        continue
                    pair = (other["person_id"], other["alt_person_id"])  # already in "Ana or Ben" order
                    if guess & set(pair) and not set(pair) & sure:
                        put(i, "person_id", pair[0])
                        put(i, "alt_person_id", pair[1])
                        put(i, "suggested_person_id", None)
                        put(i, "suggested_alt_person_id", None)
                        if st["source"] in ("auto", REVERTED):
                            put(i, "source", "accepted")
                        changed = True
                        break
        if not changed:
            break
    return extra


def _record_with_twins(s: Session, changes: list[tuple], description: str) -> Optional[str]:
    """Record changes plus what they imply for twins in the same photos, as one undoable batch."""
    extra = twin_deductions(s, changes)
    if extra:
        n = len({obj.id for obj, _, _ in extra})
        description += f", and the twin on {n} other face{'s' if n != 1 else ''}"
    return editlog.record(s, changes + extra, description)


def assign(s: Session, face_ids: list[int], person_id: Optional[int], description: str = "",
           extra: Iterable[tuple] = (), alt_person_id: Optional[int] = None) -> Optional[str]:
    """Name faces. With alt_person_id, each face is one of the two people, not known which (twins)."""
    if person_id is None or alt_person_id == person_id:
        alt_person_id = None
    if alt_person_id is not None:  # one order per pair, alphabetical: always "Ana or Ben"
        a, b = s.get(Person, person_id), s.get(Person, alt_person_id)
        if name_order(b.name) < name_order(a.name):
            person_id, alt_person_id = alt_person_id, person_id
    faces = s.exec(select(Face).where(Face.id.in_(face_ids))).all()
    changes = list(extra)
    for f in faces:
        changes += [(f, "person_id", person_id), (f, "alt_person_id", alt_person_id), (f, "ignored", False),
                    (f, "suggested_person_id", None), (f, "suggested_alt_person_id", None)]
        if person_id is not None and f.source in ("auto", REVERTED):
            changes.append((f, "source", "manual"))
    if not description:
        who = s.get(Person, person_id).name if person_id else "nobody"
        if alt_person_id:
            who += f" or {s.get(Person, alt_person_id).name}"
        description = f"{len(faces)} face(s) → {who}"
    return _record_with_twins(s, changes, description)


def photo_year(photo: Optional[Photo]) -> Optional[int]:
    """The photo's year: entered, else estimated."""
    return None if photo is None else photo.t_year if photo.t_year is not None else photo.i_year


def known_age(photo: Optional[Photo], person: Optional[Person]) -> Optional[int]:
    """This person's age in this photo: the photo's year minus their birth year, or None.

    How old a face *looks* (Face.est_age) is deliberately not used here: it's only an age group
    estimate (faces.estimate_age), while a birth year gives the age exactly."""
    year = photo_year(photo)
    if person is None or person.birth_year is None or year is None:
        return None
    return max(0, year - person.birth_year)


def accept(s: Session, face_ids: list[int], description: str | None = None) -> Optional[str]:
    """Confirm automatic names and suggestions; confirmed faces become exemplars."""
    changes = []
    for f in s.exec(select(Face).where(Face.id.in_(face_ids))).all():
        if f.person_id is None and f.suggested_person_id is not None:
            changes.append((f, "person_id", f.suggested_person_id))
            if f.suggested_alt_person_id is not None:  # "Ana or Ben?" -> yes, one of the two
                changes.append((f, "alt_person_id", f.suggested_alt_person_id))
        if f.person_id is not None or f.suggested_person_id is not None:
            changes += [(f, "suggested_person_id", None), (f, "suggested_alt_person_id", None)]
            if f.source in ("auto", REVERTED):
                changes.append((f, "source", "accepted"))
    return _record_with_twins(s, changes, description or f"confirm {len(face_ids)} name(s)")


def run_accept_guesses(min_percent: float, ctx: JobContext = NULL_CTX) -> dict:
    """Confirm every guessed name (automatic name or suggestion) whose match score is at least
    ``min_percent``, as one undoable batch. Names a person gave are never touched."""
    if not 0 < min_percent <= 100:
        raise ValueError(f"threshold must be between 1 and 100 percent, got {min_percent}")
    threshold = min_percent / 100
    with session_scope() as s:
        guesses = s.exec(
            select(Face).where(
                Face.ignored == False,  # noqa: E712
                ((Face.source == "auto") & (Face.person_id != None)) | (Face.suggested_person_id != None),  # noqa: E711
            )
        ).all()
        chosen = [f.id for f in guesses if f.confidence is not None and f.confidence >= threshold]
        ctx.progress(0, len(chosen), f"accepting guesses ≥{min_percent:g}%")
        batch = accept(s, chosen, f"confirm {len(chosen)} guess(es) ≥{min_percent:g}%") if chosen else None
    return {"min_percent": min_percent, "guesses": len(guesses), "accepted": len(chosen), "batch_id": batch}


def reject(s: Session, face_ids: list[int], person_id: Optional[int] = None) -> Optional[str]:
    """"Not this person": remember it so the same name isn't suggested again for this face.

    On a one-of-two face (twins), "not Ana" leaves it as the other person; without person_id
    (or naming neither of the two) it's "neither of them"."""
    changes = []
    for f in s.exec(select(Face).where(Face.id.in_(face_ids))).all():
        if f.alt_person_id:
            pair = {f.person_id, f.alt_person_id}
            if person_id in pair:
                other = (pair - {person_id}).pop()
                rejected = sorted(set(f.rejected_person_ids or []) | {person_id})
                changes += [(f, "person_id", other), (f, "alt_person_id", None), (f, "rejected_person_ids", rejected)]
            else:
                rejected = sorted(set(f.rejected_person_ids or []) | pair)
                changes += [(f, "person_id", None), (f, "alt_person_id", None), (f, "rejected_person_ids", rejected)]
            continue
        target = f.person_id or f.suggested_person_id
        if target is None:
            continue
        # "Ana or Ben?" -> no: neither of them.
        targets = {target} | ({f.suggested_alt_person_id} if f.person_id is None and f.suggested_alt_person_id else set())
        rejected = sorted(set(f.rejected_person_ids or []) | targets)
        changes += [(f, "person_id", None), (f, "suggested_person_id", None), (f, "suggested_alt_person_id", None),
                    (f, "rejected_person_ids", rejected)]
    return _record_with_twins(s, changes, f"not that person ({len(face_ids)} face(s))")


def revert_run(s: Session, run_id: str) -> Optional[str]:
    """Clear one naming run's automatic names (as an undoable batch).

    The faces are marked so later runs only suggest names for them; otherwise the next
    run, which almost any edit triggers, would name them again. Date estimates can't be
    reverted this way: they're recomputed from their evidence, so fix the evidence instead.
    """
    if not run_id.startswith("names-"):
        raise ValueError("only naming runs can be reverted; date estimates follow their evidence")
    changes = []
    for f in s.exec(select(Face).where(Face.run_id == run_id, Face.source == "auto", Face.person_id != None)).all():  # noqa: E711
        changes += [(f, "person_id", None), (f, "source", REVERTED)]
    return editlog.record(s, changes, f"revert {run_id}")


def set_ignored(s: Session, face_ids: list[int], ignored: bool) -> Optional[str]:
    faces = s.exec(select(Face).where(Face.id.in_(face_ids))).all()
    changes = [(f, "ignored", ignored) for f in faces]
    if ignored:
        changes += [(f, k, None) for f in faces for k in ("person_id", "alt_person_id")]
    return editlog.record(s, changes, f"{'ignore' if ignored else 'un-ignore'} {len(faces)} face(s)")


def merge_people(s: Session, source_id: int, target_id: int) -> Optional[str]:
    faces = s.exec(select(Face).where((Face.person_id == source_id) | (Face.alt_person_id == source_id))).all()
    src, dst = s.get(Person, source_id), s.get(Person, target_id)
    changes = []
    for f in faces:
        first = target_id if f.person_id == source_id else f.person_id
        alt = target_id if f.alt_person_id == source_id else f.alt_person_id
        # "Sam or Sammy", once Sammy turns out to be Sam, is just Sam.
        changes += [(f, "person_id", first), (f, "alt_person_id", None if alt == first else alt)]
    for field in ("birth_year", "birth_month", "birth_day", "maiden_name"):  # what only the other one had
        if getattr(dst, field) is None and getattr(src, field) is not None:
            changes.append((dst, field, getattr(src, field)))
    from .family import merge_changes

    changes += merge_changes(s, source_id, target_id)
    if src.kind == "pet" and dst.kind != "pet":  # "person" is only the default; "pet" was tagged on purpose
        changes.append((dst, "kind", "pet"))
    return editlog.record(s, changes, f"merge {src.name} into {dst.name}")


# --- crops ----------------------------------------------------------------------------


def face_crop(f: Face, p: Photo, size: int = 200) -> Path:
    """Square-ish crop around a face in the photo's current rotation, cached on disk."""
    settings = get_settings()
    box = rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation)
    key = f"{f.id}_{p.rotation}_{hash(box) & 0xffffffff:x}_{size}"
    out = settings.data_dir / "faces" / f"{key}.jpg"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    img = open_display(settings.photos_root / p.rel_path, p.rotation, max_size=DETECT_EDGE).convert("RGB")
    W, H = img.size
    x, y, w, h = box
    cx, cy, side = (x + w / 2) * W, (y + h / 2) * H, max(w * W, h * H) * 1.5
    crop = img.crop((int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2)))
    crop.thumbnail((size, size), Image.Resampling.LANCZOS)
    save_jpeg(crop, out, quality=85)
    return out
