"""Permanent layer: DB snapshots, truth.json, checksum manifest, fixity, restore."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlmodel import select

from . import editlog, places
from .config import get_settings
from .db import get_meta, session_scope, set_meta
from .images import sha256_file
from .jobs_ctx import NULL_CTX, JobContext
from .models import EventInstance, EventKind, Face, LooseBack, Person, Photo, Relationship, Suggestion, utcnow
from .services import TRUSTED_FIELDS, date_changes, event_date, get_or_create_instance

log = logging.getLogger(__name__)

TRUTH_FORMAT_VERSION = 1
# Owner recorded for truth files written before databases had ids.
LEGACY_OWNER = "legacy"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# Snapshots are taken after nearly every job, so "the newest N" can cover less than an
# hour. Beyond the newest few, keep the newest snapshot of each of the last 24 hours, 14
# days, 8 weeks and 12 months that have any. Pre-upgrade snapshots are never pruned.
SNAPSHOT_TIERS = (("%Y%m%d%H", 24), ("%Y%m%d", 14), ("%G%V", 8), ("%Y%m", 12))


def _snapshot_time(path: Path) -> datetime | None:
    try:  # shoebox-20261028-165725-475330-<reason>.db
        return datetime.strptime(path.name[len("shoebox-"):][:22], "%Y%m%d-%H%M%S-%f")
    except ValueError:
        return None


def prune_snapshots(out_dir: Path, keep_recent: int) -> list[Path]:
    """Delete regular snapshots outside the retention tiers; returns what was deleted."""
    dated = sorted(
        ((when, path) for path in out_dir.glob("shoebox-*.db")
         if "pre-upgrade" not in path.name and (when := _snapshot_time(path)) is not None),
        reverse=True,
    )
    keep = {path for _, path in dated[:keep_recent]}
    for fmt, count in SNAPSHOT_TIERS:
        seen: set[str] = set()
        for when, path in dated:  # newest first, so the first one per bucket is its newest
            bucket = when.strftime(fmt)
            if bucket not in seen:
                if len(seen) == count:
                    break
                seen.add(bucket)
                keep.add(path)
    removed = [path for _, path in dated if path not in keep]
    for path in removed:
        path.unlink(missing_ok=True)
    return removed


def _prune(directory: Path, pattern: str, keep: int) -> None:
    files = sorted(directory.glob(pattern))
    for old in files[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)


def snapshot(reason: str = "manual") -> Path:
    """Consistent online copy of the live DB via VACUUM INTO."""
    settings = get_settings()
    out_dir = settings.backup_dir / "db"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in reason)[:40]
    out = out_dir / f"shoebox-{_stamp()}-{safe}.db"
    conn = sqlite3.connect(settings.db_path, timeout=30)
    try:
        conn.execute("VACUUM INTO ?", (str(out),))
    finally:
        conn.close()
    if not reason.startswith("pre-upgrade"):
        prune_snapshots(out_dir, settings.snapshot_keep)
    return out


def pre_upgrade_snapshot(revision: str) -> Path:
    """Snapshot before a schema upgrade. If an upgrade fails at every startup, the app
    restarts in a loop; reuse the last snapshot while the database hasn't changed."""
    settings = get_settings()
    db_files = [settings.db_path, settings.db_path.with_name(settings.db_path.name + "-wal")]
    changed = max(f.stat().st_mtime for f in db_files if f.exists())
    earlier = sorted((settings.backup_dir / "db").glob(f"shoebox-*-pre-upgrade-{revision}.db"))
    if earlier and earlier[-1].stat().st_mtime >= changed:
        return earlier[-1]
    return snapshot(f"pre-upgrade-{revision}")


# --- truth.json -------------------------------------------------------------


def build_truth() -> dict:
    """Everything a person entered or confirmed, keyed so it survives renames."""
    with session_scope() as s:
        kinds = {k.id: k for k in s.exec(select(EventKind)).all()}
        instances = {i.id: i for i in s.exec(select(EventInstance)).all()}
        people = {p.id: p for p in s.exec(select(Person)).all()}
        place_names = places.names(s)
        photos_out = []
        for p in s.exec(select(Photo)).all():
            entry: dict = {}
            if p.t_year is not None and p.t_source != "event":
                entry["date"] = {f[2:]: getattr(p, f) for f in TRUSTED_FIELDS}
            if p.event_ids:
                entry["events"] = [{"kind": kinds[i.kind_id].name, "label": i.label}
                                   for i in (instances[e] for e in p.event_ids if e in instances)]
            if p.caption:
                entry["caption"] = p.caption
            # Names, not ids: truth.json stays readable, and restores into any database.
            where = places.place_of(p, place_names)
            if where["country"] or where["state"] or where["city"]:
                entry["place"] = {k: where[k] for k in ("country", "state", "city")}
            if where["location"]:
                entry["location"] = where["location"]
            if p.rotation_source == "manual":
                entry["rotation"] = p.rotation
            if p.is_dup_keeper:
                entry["dup_keeper"] = True
            if p.not_dup_of:
                entry["not_dup_of"] = p.not_dup_of
            if p.back_source == "manual":
                entry["back_date"] = {"year": p.back_year, "month": p.back_month}
            faces = [
                {
                    "box": [f.x, f.y, f.w, f.h],
                    "frame_rotation": f.frame_rotation,
                    "detector_ver": f.detector_ver,
                    "source": f.source,
                    "person": people[f.person_id].name if f.person_id else None,
                    **({"or": people[f.alt_person_id].name} if f.alt_person_id else {}),
                    "ignored": f.ignored,
                    "not": sorted(people[i].name for i in f.rejected_person_ids or [] if i in people),
                }
                for f in s.exec(select(Face).where(Face.photo_id == p.id)).all()
                if f.source in ("manual", "drawn", "accepted", "reverted") or f.ignored or f.rejected_person_ids
            ]
            if faces:
                entry["faces"] = faces
            decisions = [
                {"field": g.field, "value": g.value, "state": g.state, "source": g.source}
                for g in s.exec(
                    select(Suggestion).where(Suggestion.photo_id == p.id, Suggestion.state != "pending")
                ).all()
            ]
            if decisions:
                entry["decisions"] = decisions
            if entry:
                entry.update(sha256=p.sha256, image_data_hash=p.image_data_hash, rel_path=p.rel_path)
                photos_out.append(entry)

        loose_out = [
            {"sha256": lb.sha256, "rel_path": lb.rel_path, "date": {"year": lb.d_year, "month": lb.d_month}}
            for lb in s.exec(select(LooseBack).where(LooseBack.d_source == "manual")).all()
        ]

        return {
            "format_version": TRUTH_FORMAT_VERSION,
            "generated_at": utcnow().isoformat(),
            "db_id": get_meta(s, "db_id"),
            "people": [
                {"name": p.name, "birth_year": p.birth_year, "birth_month": p.birth_month, "birth_day": p.birth_day,
                 "maiden_name": p.maiden_name, "notes": p.notes, "kind": p.kind or "person"}
                for p in people.values()
            ],
            # Family facts people stated, by name: [kind, a, b] (a is b's parent for "parent").
            "relationships": sorted(
                [r.kind, people[r.a_id].name, people[r.b_id].name]
                for r in s.exec(select(Relationship)).all() if r.a_id in people and r.b_id in people
            ),
            "event_kinds": [
                {"name": k.name, "month": k.month, "day": k.day} for k in kinds.values() if not k.builtin
            ],
            "event_instances": [
                {"kind": kinds[i.kind_id].name, "label": i.label, "year": i.year, "month": i.month, "day": i.day}
                for i in instances.values()
            ],
            "photos": sorted(photos_out, key=lambda e: e["rel_path"]),
            "loose_backs": sorted(loose_out, key=lambda e: e["rel_path"]),
        }


def has_content(truth: dict) -> bool:
    return bool(truth.get("photos") or truth.get("people") or truth.get("loose_backs"))


def _may_replace(old: dict) -> bool:
    """Only the database that wrote truth.json (or one restored from it) may replace it.

    After the live volume is lost, the new empty database runs Import before Restore;
    without this check its first backup would overwrite the file Restore needs.
    """
    if not has_content(old):
        return True
    with session_scope() as s:
        mine, adopted = get_meta(s, "db_id"), get_meta(s, "truth_adopted")
    owner = old.get("db_id")
    return owner == mine or (owner or LEGACY_OWNER) == adopted


def export_truth() -> Path | None:
    """Write truth.json (and a history copy) if it changed. None if it belongs to another database."""
    settings = get_settings()
    truth_dir = settings.backup_dir / "truth"
    text = json.dumps(build_truth(), indent=1, ensure_ascii=False, sort_keys=True)
    current = truth_dir / "truth.json"
    if current.exists():
        old = current.read_text(encoding="utf-8")
        if _strip_ts(old) == _strip_ts(text):
            return current
        if not _may_replace(json.loads(old)):
            log.warning("not updating %s: it was written by another database; run Restore first", current)
            return None
    atomic_write(truth_dir / "history" / f"truth-{_stamp()}.json", text)
    _prune(truth_dir / "history", "truth-*.json", settings.truth_history_keep)
    atomic_write(current, text)
    return current


def latest_truth_path() -> Path:
    """truth.json, or the newest history copy that has entries if truth.json has none."""
    truth_dir = get_settings().backup_dir / "truth"
    for path in [truth_dir / "truth.json", *sorted((truth_dir / "history").glob("truth-*.json"), reverse=True)]:
        if path.exists() and has_content(json.loads(path.read_text(encoding="utf-8"))):
            return path
    raise FileNotFoundError(f"no truth file with any entries in {truth_dir}")


def _strip_ts(text: str) -> str:
    d = json.loads(text)
    d.pop("generated_at", None)
    return json.dumps(d, sort_keys=True)


# --- manifest + fixity ----------------------------------------------------------


def write_manifest() -> Path:
    """BagIt-style manifest of originals, relative to the photo root.

    Verify without the app:  cd $PHOTO_ROOT && shasum -a 256 -c $BACKUP_ROOT/manifest-sha256.txt
    """
    settings = get_settings()
    lines = []
    with session_scope() as s:
        for p in s.exec(select(Photo).where(Photo.missing == False).order_by(Photo.rel_path)).all():  # noqa: E712
            lines.append(f"{p.sha256}  {p.rel_path}")
            if p.back_rel_path and p.back_sha256:
                lines.append(f"{p.back_sha256}  {p.back_rel_path}")
        for lb in s.exec(select(LooseBack).where(LooseBack.missing == False)).all():  # noqa: E712
            lines.append(f"{lb.sha256}  {lb.rel_path}")
    lines.sort(key=lambda line: line.split("  ", 1)[1])
    out = settings.backup_dir / "manifest-sha256.txt"
    atomic_write(out, "\n".join(lines) + ("\n" if lines else ""))
    return out


def run_fixity(ctx: JobContext = NULL_CTX, photo_ids: list[int] | None = None) -> dict:
    """Re-hash originals (and backs) and compare to the recorded hashes."""
    settings = get_settings()
    root = settings.photos_root
    with session_scope() as s:
        q = select(Photo).where(Photo.missing == False)  # noqa: E712
        if photo_ids is not None:
            q = q.where(Photo.id.in_(photo_ids))
        targets = [(p.id, p.rel_path, p.sha256, p.back_rel_path, p.back_sha256) for p in s.exec(q).all()]
        loose = (
            [(lb.rel_path, lb.sha256) for lb in s.exec(select(LooseBack).where(LooseBack.missing == False)).all()]  # noqa: E712
            if photo_ids is None
            else []
        )
    changed, missing, ok = [], [], 0
    for i, (pid, rel, sha, back_rel, back_sha) in enumerate(targets):
        ctx.check_cancel()
        if i % 20 == 0:
            ctx.progress(i, len(targets), "verifying checksums")
        good = True
        for r, expected in ((rel, sha), (back_rel, back_sha)):
            if not r:
                continue
            path = root / r
            if not path.exists():
                missing.append(r)
                good = False
            elif sha256_file(path) != expected:
                changed.append(r)
                good = False
        ok += good
        with session_scope() as s:
            p = s.get(Photo, pid)
            p.fixity_checked_at = utcnow()
            p.fixity_ok = good
            s.add(p)
    for rel, expected in loose:
        path = root / rel
        if not path.exists():
            missing.append(rel)
        elif sha256_file(path) != expected:
            changed.append(rel)
    new_files: list[str] = []
    if photo_ids is None:
        from .ingest import scan_tree

        known = {t[1] for t in targets} | {t[3] for t in targets if t[3]} | {rel for rel, _ in loose}
        scan = scan_tree(root, settings.back_pattern)
        on_disk = {f.rel_path for f in scan.fronts} | {f.back_rel for f in scan.fronts if f.back_rel}
        new_files = sorted(on_disk - known | (set(scan.orphan_backs) - known))
        with session_scope() as s:
            set_meta(s, "last_fixity_at", utcnow())
    return {"checked": len(targets), "ok": ok, "changed": changed, "missing": missing, "new_files": new_files}


def fixity_due() -> bool:
    with session_scope() as s:
        last = get_meta(s, "last_fixity_at")
    if not last:
        return True
    return datetime.fromisoformat(last) < utcnow() - timedelta(days=get_settings().fixity_interval_days)


# A database snapshot after a job is skipped if the last one is newer than this many minutes
# (Settings page, per collection; 0 = after every job). Tagging queues a job for nearly every
# edit, and each snapshot is a full copy of the database: this keeps that from wearing out an SD
# card or filling the backup disk. truth.json is still written after every job.
SNAPSHOT_GAP_KEY = "snapshot_gap_minutes"
SNAPSHOT_GAP_DEFAULT = 30


def snapshot_gap_minutes() -> int:
    with session_scope() as s:
        return int(get_meta(s, SNAPSHOT_GAP_KEY, SNAPSHOT_GAP_DEFAULT))


def _minutes_since_last_snapshot() -> float | None:
    newest = max((p.stat().st_mtime for p in (get_settings().backup_dir / "db").glob("shoebox-*.db")), default=None)
    return None if newest is None else (time.time() - newest) / 60


def run_backup(reason: str = "manual", after_job: bool = False) -> dict:
    """Snapshot the database, export truth.json and write the manifest. ``after_job``: the
    automatic backup after a job, whose snapshot is skipped if one was taken recently."""
    truth = export_truth()
    gap, since = (snapshot_gap_minutes(), _minutes_since_last_snapshot()) if after_job else (0, None)
    if gap > 0 and since is not None and since < gap:
        snap = f"skipped: the last snapshot is {since:.0f} min old (Settings: at most one every {gap} min)"
    else:
        snap = str(snapshot(reason))
    return {
        "snapshot": snap,
        "truth": str(truth) if truth else "not updated: truth.json belongs to another database (run Restore)",
        "manifest": str(write_manifest()),
    }


# --- restore -------------------------------------------------------------------


def _restore_faces(s, p: Photo, entries: list[dict]) -> None:
    """Re-attach named/ignored faces: match a detected face by overlap, else recreate the box."""
    from .faces import iou, rotate_box
    from .people import MATCH_IOU, get_or_create_person

    existing = list(s.exec(select(Face).where(Face.photo_id == p.id)).all())
    for e in entries:
        box = rotate_box(tuple(e["box"]), e.get("frame_rotation", 0), p.rotation)
        match = max(
            existing,
            key=lambda f: iou(rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation), box),
            default=None,
        )
        if match is None or iou(rotate_box((match.x, match.y, match.w, match.h), match.frame_rotation, p.rotation), box) < MATCH_IOU:
            match = Face(photo_id=p.id, x=box[0], y=box[1], w=box[2], h=box[3], frame_rotation=p.rotation,
                         source=e.get("source") or "drawn")
            s.add(match)
            s.flush()
            existing.append(match)
        person_id = get_or_create_person(s, e["person"]).id if e.get("person") else None
        alt_id = get_or_create_person(s, e["or"]).id if e.get("or") and person_id else None
        changes = [(match, "person_id", person_id), (match, "alt_person_id", alt_id),
                   (match, "ignored", bool(e.get("ignored")))]
        if e.get("not"):
            changes.append((match, "rejected_person_ids", sorted(get_or_create_person(s, n).id for n in e["not"])))
        if e.get("source") in ("manual", "drawn", "accepted", "reverted"):
            changes.append((match, "source", e["source"]))
        editlog.record(s, changes, f"restore faces {p.rel_path}", actor="restore")


def restore_truth(truth: dict, ctx: JobContext = NULL_CTX) -> dict:
    """Apply a truth export onto the current DB (photos must already be ingested)."""
    if truth.get("format_version", 0) > TRUTH_FORMAT_VERSION:
        raise ValueError(f"truth format {truth['format_version']} is newer than supported {TRUTH_FORMAT_VERSION}")
    matched, unmatched = 0, []
    entries = truth.get("photos", [])
    # One transaction, so no progress updates inside it: they'd wait on this transaction's own lock.
    ctx.progress(0, len(entries), "restoring")
    with session_scope() as s:
        if s.exec(select(Photo.id).limit(1)).first() is None:
            raise ValueError("No photos are imported yet. Run Import first, then Restore.")
        for person in truth.get("people", []):
            existing = s.exec(select(Person).where(Person.name == person["name"])).first()
            changes = []
            if existing is None:
                existing = Person(name=person["name"])
                s.add(existing)
                s.flush()
            for f in ("birth_year", "birth_month", "birth_day", "maiden_name", "notes"):
                changes.append((existing, f, person.get(f)))
            changes.append((existing, "kind", person.get("kind") or "person"))  # older truth files: a person
            editlog.record(s, changes, f"restore person {person['name']}", actor="restore")
        by_name = {p.name: p for p in s.exec(select(Person)).all()}
        have = {(r.kind, r.a_id, r.b_id) for r in s.exec(select(Relationship)).all()}
        for kind, a, b in truth.get("relationships", []):
            if a in by_name and b in by_name and (kind, by_name[a].id, by_name[b].id) not in have:
                editlog.record(s, [(Relationship(kind=kind, a_id=by_name[a].id, b_id=by_name[b].id), editlog.CREATED, True)],
                               f"restore {kind} {a} / {b}", actor="restore")
        for k in truth.get("event_kinds", []):
            if not s.exec(select(EventKind).where(EventKind.name == k["name"])).first():
                s.add(EventKind(name=k["name"], month=k.get("month"), day=k.get("day")))
        s.flush()
        kinds = {k.name: k for k in s.exec(select(EventKind)).all()}
        for i in truth.get("event_instances", []):
            inst = get_or_create_instance(s, kinds[i["kind"]], i.get("year"), i["label"])
            inst.month, inst.day = i.get("month"), i.get("day")
            s.add(inst)

        for e in entries:
            p = (
                s.exec(select(Photo).where(Photo.sha256 == e["sha256"])).first()
                or (e.get("image_data_hash") and s.exec(select(Photo).where(Photo.image_data_hash == e["image_data_hash"])).first())
                or s.exec(select(Photo).where(Photo.rel_path == e["rel_path"])).first()
            )
            if not p:
                unmatched.append(e["rel_path"])
                continue
            matched += 1
            changes = []
            if "date" in e:
                changes += [(p, f, e["date"].get(f[2:])) for f in TRUSTED_FIELDS]  # older backups: no months
            events = e.get("events") or ([e["event"]] if "event" in e else [])  # older backups: one event
            if events:
                insts = [get_or_create_instance(s, kinds[x["kind"]], None, x["label"]) for x in events]
                changes.append((p, "event_ids", list(dict.fromkeys(i.id for i in insts))))
                # Dates that came from a dated event aren't stored; derive them again as bulk_update does.
                ev = next((d for d in map(event_date, insts) if d), None)
                if "date" not in e and ev and (p.t_year is None or p.t_source == "event"):
                    changes += date_changes(p, ev, "event")
            if "caption" in e:
                changes.append((p, "caption", e["caption"]))
            if "place" in e:
                changes += places.set_changes(s, [p], {f: e["place"].get(f) or "" for f in ("country", "state", "city")})
            if "location" in e:
                changes += places.set_changes(s, [p], {"location": e["location"] or ""})
            if "rotation" in e:
                changes += [(p, "rotation", e["rotation"]), (p, "rotation_source", "manual")]
            if e.get("dup_keeper"):
                changes.append((p, "is_dup_keeper", True))
            if e.get("not_dup_of"):
                changes.append((p, "not_dup_of", sorted(set(p.not_dup_of or []) | set(e["not_dup_of"]))))
            if "back_date" in e:
                changes += [
                    (p, "back_year", e["back_date"]["year"]),
                    (p, "back_month", e["back_date"]["month"]),
                    (p, "back_source", "manual"),
                ]
            editlog.record(s, changes, f"restore {p.rel_path}", actor="restore")
            _restore_faces(s, p, e.get("faces", []))
        for e in truth.get("loose_backs", []):
            lb = (
                s.exec(select(LooseBack).where(LooseBack.sha256 == e["sha256"])).first()
                or s.exec(select(LooseBack).where(LooseBack.rel_path == e["rel_path"])).first()
            )
            if not lb:
                unmatched.append(e["rel_path"])
                continue
            matched += 1
            editlog.record(
                s,
                [(lb, "d_year", e["date"]["year"]), (lb, "d_month", e["date"]["month"]),
                 (lb, "d_source", "manual"), (lb, "d_confidence", 1.0)],
                f"restore {lb.rel_path}",
                actor="restore",
            )
        total = len(entries) + len(truth.get("loose_backs", []))
        if total and not matched:
            raise ValueError(
                f"None of the {total} photos and backs in the truth file match an imported file, so nothing was "
                "restored. Check that PHOTO_ROOT points at the same scans and that Import has finished."
            )
        # From now on this database owns the truth file (see _may_replace).
        set_meta(s, "truth_adopted", truth.get("db_id") or LEGACY_OWNER)
    from .estimate import run_estimates
    from .ingest import group_duplicates

    group_duplicates()  # restored "not duplicates" marks split their groups again
    run_estimates()
    return {"matched": matched, "unmatched": unmatched}
