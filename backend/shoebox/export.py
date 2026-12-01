"""Export: embedded-metadata copies (primary) and an XMP sidecar overlay.

Originals are never written. Copies go to <backup>/export/<YYYY>/ with
chronological names; sidecars go to <backup>/sidecars/<rel_path>.xmp
(the ``file.jpg.xmp`` convention Immich and digiKam read).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

from sqlmodel import Session, select

from .backup import atomic_write, run_fixity
from .config import get_settings
from .dates import export_calendar_date, months_label, xmp_partial
from .db import session_scope
from .exif import ExifTool, escape
from .jobs_ctx import NULL_CTX, JobContext
from .faces import rotate_box
from . import geo, places
from .models import Album, EventInstance, EventKind, Face, Person, Photo

log = logging.getLogger(__name__)

EXPORT_VERSION = 5  # 2: people keywords and MWG face regions; 3: GPS for the city, structured caption;
# 4: only dates set or accepted by a person, and no scanner dates; 5: undated copies on 1 Jan 1900
FIRST_TIME = 9 * 3600  # ordinals count seconds from 09:00:00
ROT_FROM_ORIENTATION = {1: 0, 6: 90, 3: 180, 8: 270}
ORIENTATION_FROM_ROT = {v: k for k, v in ROT_FROM_ORIENTATION.items()}
IPTC_FORMATS = {".jpg", ".jpeg", ".tif", ".tiff"}
# The only dates that leave the app: typed or picked by a person, or an estimate a person accepted.
# Every other date (estimates, the back, an event's date, the scanner's own dates) has no value for
# scans of old prints, so those photos export with no date at all.
EXPORTED_DATE_SOURCES = {"manual", "accepted"}
# Date tags a scan file may carry (the scanner's clock): cleared on every copy before ours are written.
# Photos with no date a person set: an impossible date, so apps like Apple Photos (which always
# show some date, falling back to the file's own) keep them together at the start of the library
# instead of on the day they were scanned or exported. Marked date:unknown, precision "unknown".
NO_DATE = (1900, 1, 1)
SCAN_DATE_TAGS = [
    "-AllDates=", "-EXIF:OffsetTime=", "-EXIF:OffsetTimeOriginal=", "-EXIF:OffsetTimeDigitized=",
    "-EXIF:SubSecTime=", "-EXIF:SubSecTimeOriginal=", "-EXIF:SubSecTimeDigitized=",
    "-XMP-exif:DateTimeOriginal=", "-XMP-exif:DateTimeDigitized=", "-XMP-xmp:CreateDate=", "-XMP-xmp:ModifyDate=",
    "-XMP-xmp:MetadataDate=", "-XMP-photoshop:DateCreated=", "-IPTC:DateCreated=", "-IPTC:TimeCreated=",
    "-IPTC:DigitalCreationDate=", "-IPTC:DigitalCreationTime=",
]


@dataclass
class ExportItem:
    photo_id: int
    rel_path: str
    sha256: str
    image_data_hash: str | None
    album_name: str
    album_order: int
    album_index: int
    year: int | None  # None: no date entered or estimated (exported to undated/, its own dates untouched)
    month: int | None
    day: int | None
    precision: str | None
    inferred: bool
    date_source: str | None
    confidence: float | None
    run_id: str | None
    exif_orientation: int
    rotation: int
    scan_datetime: str | None
    caption: str | None
    # Each of the photo's events, as (kind, label): ("Christmas", "Christmas 1985").
    events: list[tuple[str, str]]
    keywords: list[str] = field(default_factory=list)
    hierarchical: list[str] = field(default_factory=list)
    people: list[str] = field(default_factory=list)
    pets: list[str] = field(default_factory=list)
    country: str | None = None
    state: str | None = None
    city: str | None = None  # named animals: keywords and "Pet" regions, never PersonInImage
    months: list[int] | None = None  # some months, not known which: the date is the 1st of the first
    location: str | None = None  # a general area ("Cape Cod"): a keyword, not an IPTC place field
    gps: tuple[float, float] | None = None  # (latitude, longitude): the city's centre, or Disney's castle
    # Named faces: (name, x, y, w, h) normalized, in the display frame at the photo's rotation.
    faces: list[tuple[str, float, float, float, float]] = field(default_factory=list)
    width: int = 0  # display size at rotation 0 (after the file's own EXIF orientation)
    height: int = 0
    cal: tuple[int, int, int] = (0, 0, 0)
    ordinal: int = 0

    @property
    def clock(self) -> time:
        # Undated (NO_DATE): each album gets its own stretch of the day, in album order, so the
        # time never changes when other photos are dated (no mass re-export).
        start = FIRST_TIME + self.ordinal if self.dated else self.album_order * 2000 + self.album_index
        secs = min(start, 24 * 3600 - 1)
        return time(secs // 3600, secs % 3600 // 60, secs % 60)

    @property
    def dated(self) -> bool:
        return self.year is not None

    def export_name(self) -> str:
        y, m, d = self.cal
        stem = Path(self.rel_path).stem
        ext = Path(self.rel_path).suffix.lower()
        if not self.dated:
            return f"undated/{_slug(self.album_name)}_{self.album_index + 1:04d}_{_slug(stem)}{ext}"
        return f"{y:04d}/{y:04d}-{m:02d}-{d:02d}_{self.ordinal:04d}_{_slug(self.album_name)}_{_slug(stem)}{ext}"

    def signature(self) -> str:
        d = {k: v for k, v in self.__dict__.items()}
        for later in ("pets", "country", "state", "city", "location", "months"):  # added later: photos without them keep
            if not d[later]:  # their fingerprint, so there's no mass re-export
                del d[later]
        d["v"] = EXPORT_VERSION
        return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()



def _face_name(f, names: dict[int, str]) -> str:
    """A face's name in exports: "Ana", or "Ana or Ben" for a one-of-two face (twins)."""
    from .people import name_order

    if not f.alt_person_id:
        return names[f.person_id]
    return " or ".join(sorted((names[f.person_id], names[f.alt_person_id]), key=name_order))

def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:40] or "x"


def build_plan(session: Session) -> list[ExportItem]:
    """Dated photos in chronological order with per-date ordinals across all albums."""
    albums = {a.id: a for a in session.exec(select(Album)).all()}
    kinds = {k.id: k for k in session.exec(select(EventKind)).all()}
    instances = {i.id: i for i in session.exec(select(EventInstance)).all()}
    photos = session.exec(select(Photo).where(Photo.missing == False)).all()  # noqa: E712
    place_names = places.names(session)
    everyone = session.exec(select(Person)).all()
    names = {p.id: p.name for p in everyone}
    pet_ids = {p.id for p in everyone if p.kind == "pet"}
    faces_by_photo: dict[int, list[Face]] = {}
    # Only names a person gave or confirmed leave the app; automatic names stay in review.
    for f in session.exec(
        select(Face).where(Face.person_id != None, Face.ignored == False, Face.source != "auto")  # noqa: E711,E712
    ).all():
        faces_by_photo.setdefault(f.photo_id, []).append(f)

    # Per duplicate group: every photo marked to keep (one, or all after "Keep both"), else the lowest id.
    groups: dict[int, list[Photo]] = {}
    for p in photos:
        if p.dup_group_id is not None:
            groups.setdefault(p.dup_group_id, []).append(p)
    skip = set()
    for members in groups.values():
        keep = {m.id for m in members if m.is_dup_keeper} or {min(m.id for m in members)}
        skip |= {m.id for m in members if m.id not in keep}

    items: list[ExportItem] = []
    for p in photos:
        if p.id in skip:
            continue
        # Only a person's date counts; anything else is exported as no date (see EXPORTED_DATE_SOURCES).
        trusted = p.t_year is not None and p.t_source in EXPORTED_DATE_SOURCES
        inferred = False
        year = p.t_year if trusted else None
        album = albums[p.album_id]
        insts = [instances[e] for e in (p.event_ids or []) if e in instances]
        it = ExportItem(
            photo_id=p.id,
            rel_path=p.rel_path,
            sha256=p.sha256,
            image_data_hash=p.image_data_hash,
            album_name=album.name,
            album_order=album.sort_order,
            album_index=p.album_index,
            year=year,
            month=p.t_month if trusted else None,
            day=p.t_day if trusted else None,
            precision=p.t_precision if trusted else None,
            months=p.t_months if trusted else None,
            inferred=inferred,
            date_source=p.t_source if trusted else None,
            confidence=1.0 if trusted else None,
            run_id=None,
            exif_orientation=p.exif_orientation,
            rotation=p.rotation,
            scan_datetime=p.scan_datetime,
            caption=p.caption,
            events=[(kinds[i.kind_id].name, i.label) for i in insts],
            **places.place_of(p, place_names),
        )
        if it.dated:
            it.cal = export_calendar_date(it.year, it.month, it.day, it.precision, it.months)
        kw, hier = [], []
        for kind, label in it.events:
            kw.append(kind)
            hier.append(f"Events|{kind}|{label}")
            if label != kind:
                kw.append(label)
        for f in sorted(faces_by_photo.get(p.id, []), key=lambda f: f.x):
            it.faces.append((_face_name(f, names), *rotate_box((f.x, f.y, f.w, f.h), f.frame_rotation, p.rotation)))
        mine = faces_by_photo.get(p.id, [])
        named = {f.person_id for f in mine if not f.alt_person_id}
        # "Ana or Ben" (twins) is kept together as one name: it's not known which of them it is.
        either = sorted({_face_name(f, names) for f in mine if f.alt_person_id})
        it.people = sorted({names[i] for i in named if i not in pet_ids}) + either
        it.pets = sorted({names[i] for i in named if i in pet_ids})
        it.width, it.height = p.width or 0, p.height or 0
        kw += it.people + it.pets
        hier += [f"People|{name}" for name in it.people] + [f"Pets|{name}" for name in it.pets]
        it.gps = geo.locate(it.country, it.state, it.city)
        place = [v for v in (it.country, it.state, it.city) if v]
        if place:
            kw += place
            hier.append("Places|" + "|".join(place))
        if it.location:
            if it.location not in kw:
                kw.append(it.location)
            hier.append(f"Locations|{it.location}")
        if it.months:
            kw.append(months_label(it.months))
            hier.append(f"Dates|Months|{months_label(it.months)}")
        kw.append(f"Album: {album.name}")
        hier.append(f"Albums|{album.name}")
        if not it.dated:
            kw.append("date:unknown")
            hier.append("Dates|Unknown")
        elif inferred or it.precision in ("range", "decade"):
            kw.append("date:estimated")
            hier.append("Dates|Estimated")
        it.keywords, it.hierarchical = kw, hier
        items.append(it)

    # Dated photos first, chronologically; undated ones after, in album order.
    items.sort(key=lambda i: (not i.dated, i.cal, i.album_order, i.album_index, i.photo_id))
    prev, n = None, 0
    for it in items:
        if not it.dated:
            break  # undated copies: NO_DATE, timed by album and place in it (see ExportItem.clock)
        n = n + 1 if it.cal == prev else 0
        it.ordinal, prev = n, it.cal
    return items


def place_label(it: ExportItem) -> str:
    """"Wellfleet, Massachusetts, United States": the place as one line, most specific first."""
    return ", ".join(v for v in (it.city, it.state, it.country) if v)


def description(it: ExportItem) -> str:
    """The exported caption (what Apple Photos shows as the caption), one item per line:
    the place, the event, the caption typed in Shoebox, then each named face and where it is
    ("Mom - 412, 230 px": the face's centre, from the top-left of the photo as it's shown)."""
    lines = []
    if place_label(it):
        lines.append(place_label(it))
    if it.events:
        lines.append(", ".join(label for _, label in it.events))
    if it.caption and it.caption.strip():
        lines.append(it.caption.strip())
    w, h = _dims(it, it.rotation)
    for name, x, y, fw, fh in it.faces:
        lines.append(f"{name} - {round((x + fw / 2) * w)}, {round((y + fh / 2) * h)} px" if w and h else name)
    return "\n".join(lines)


def gps_args(it: ExportItem) -> list[str]:
    """Map coordinates in EXIF (what Apple Photos reads) and XMP; none written means any the scan
    file carried are cleared, so a copy never keeps a stray location."""
    if it.gps is None:
        return [f"-{g}:{t}=" for g in ("EXIF", "XMP-exif") for t in ("GPSLatitude", "GPSLongitude")] + [
            "-EXIF:GPSLatitudeRef=", "-EXIF:GPSLongitudeRef="]
    lat, lon = it.gps
    return [
        f"-EXIF:GPSLatitude={abs(lat):.6f}", f"-EXIF:GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
        f"-EXIF:GPSLongitude={abs(lon):.6f}", f"-EXIF:GPSLongitudeRef={'E' if lon >= 0 else 'W'}",
        f"-XMP-exif:GPSLatitude={lat:.6f}", f"-XMP-exif:GPSLongitude={lon:.6f}",
    ]


def _struct(value: str) -> str:
    """Escape a value inside an exiftool serialized structure."""
    return "".join("|" + c if c in ",]}|=[{" else c for c in escape(value))


def region_args(it: ExportItem, frame_rot: int, dims: tuple[int, int]) -> list[str]:
    """MWG face regions for named faces. frame_rot: rotation of the pixels the regions describe,
    relative to the photo's display at rotation 0; dims: those pixels' width and height."""
    if not it.faces or not all(dims):
        return ["-XMP-mwg-rs:RegionInfo="]
    regions = []
    pets = set(it.pets)
    for name, x, y, w, h in it.faces:
        bx, by, bw, bh = rotate_box((x, y, w, h), it.rotation, frame_rot)
        regions.append(
            "{Area={X=%.5f,Y=%.5f,W=%.5f,H=%.5f,Unit=normalized},Name=%s,Type=%s}"
            % (bx + bw / 2, by + bh / 2, bw, bh, _struct(name), "Pet" if name in pets else "Face")
        )
    w, h = dims
    return [f"-XMP-mwg-rs:RegionInfo={{AppliedToDimensions={{W={w},H={h},Unit=pixel}},RegionList=[{','.join(regions)}]}}"]


def _dims(it: ExportItem, rot: int) -> tuple[int, int]:
    return (it.height, it.width) if rot % 180 else (it.width, it.height)


def tag_args(it: ExportItem, tz: str, ext: str) -> list[str]:
    # The scanner's dates are cleared first (SCAN_DATE_TAGS); then the person's date, or NO_DATE.
    y, m, d = it.cal if it.dated else NO_DATE
    c = it.clock
    stamp = f"{y:04d}:{m:02d}:{d:02d} {c.hour:02d}:{c.minute:02d}:{c.second:02d}"
    args = [
        *SCAN_DATE_TAGS,
        f"-EXIF:DateTimeOriginal={stamp}",
        f"-EXIF:OffsetTimeOriginal={tz}",
        f"-XMP-exif:DateTimeOriginal={stamp}{tz}",
        f"-XMP-xmp:CreateDate={stamp}{tz}",
    ]
    if it.dated:  # an 1900 file date is left alone: some file systems and tools mishandle it
        args.append(f"-FileModifyDate={stamp}{tz}")
    args += [
        "-XMP-dc:Subject=",
        "-XMP-lr:HierarchicalSubject=",
        "-XMP-iptcExt:Event=",
        "-XMP-dc:Description=",
    ]
    args += [f"-XMP-dc:Subject={escape(k)}" for k in it.keywords]
    args += [f"-XMP-lr:HierarchicalSubject={escape(h)}" for h in it.hierarchical]
    if it.events:  # one text field: the events' names together
        args.append(f"-XMP-iptcExt:Event={escape(', '.join(label for _, label in it.events))}")
    args.append("-XMP-iptcExt:PersonInImage=")
    args += [f"-XMP-iptcExt:PersonInImage={escape(n)}" for n in it.people]
    text = description(it)
    args += [f"-XMP-dc:Description={escape(text)}", f"-EXIF:ImageDescription={escape(text)}"]
    args += gps_args(it)
    # Place as text too: XMP photoshop fields, and IPTC below for older readers.
    for tag, value in (("Country", it.country), ("State", it.state), ("City", it.city)):
        if value:
            args.append(f"-XMP-photoshop:{tag}={escape(value)}")
    if ext in IPTC_FORMATS:
        args += ["-IPTC:CodedCharacterSet=UTF8", "-IPTC:Keywords="]
        args += [f"-IPTC:Keywords={escape(k)}" for k in it.keywords]
        # IPTC allows 2000 bytes; the XMP and EXIF descriptions above carry the whole text.
        iptc = text.encode()[:2000].decode(errors="ignore")
        args.append(f"-IPTC:Caption-Abstract={escape(iptc)}")
        for tag, value in (("Country-PrimaryLocationName", it.country), ("Province-State", it.state), ("City", it.city)):
            if value:
                args.append(f"-IPTC:{tag}={escape(value)}")
        args.append("-Photoshop:IPTCDigest=new")
    args += [
        f"-XMP-shoebox:PhotoID={it.photo_id}",
        f"-XMP-shoebox:OriginalSHA256={it.sha256}",
        f"-XMP-shoebox:OriginalPath={escape(it.rel_path)}",
        f"-XMP-shoebox:DateSource={it.date_source or ''}",
        f"-XMP-shoebox:DatePrecision={(it.precision or 'year') if it.dated else 'unknown'}",
    ]
    if it.image_data_hash:
        args.append(f"-XMP-shoebox:ImageDataHash={it.image_data_hash}")
    if it.confidence is not None:
        args.append(f"-XMP-shoebox:DateConfidence={it.confidence:.3f}")
    if it.run_id:
        args.append(f"-XMP-shoebox:RunID={it.run_id}")
    # Written last so nothing else overwrites the partial date.
    if it.dated:
        args.append(f"-XMP-photoshop:DateCreated#={xmp_partial(it.year, it.month, it.day, it.precision)}")
    return args


def _bake_rotation(src: Path, tmp: Path, it: ExportItem) -> tuple[bool, int | None]:
    """Copy src to tmp, baking rotation into pixels when lossless.

    Returns (baked, orientation_tag_to_write).
    """
    base = ROT_FROM_ORIENTATION.get(it.exif_orientation)
    if base is None:  # mirrored orientation: leave the file's own tag alone
        shutil.copyfile(src, tmp)
        return False, None
    total = (base + it.rotation) % 360
    if total == 0:
        shutil.copyfile(src, tmp)
        return True, 1 if it.exif_orientation != 1 else None
    if src.suffix.lower() in (".jpg", ".jpeg"):
        proc = subprocess.run(
            ["jpegtran", "-copy", "all", "-perfect", "-rotate", str(total), "-outfile", str(tmp), str(src)],
            capture_output=True,
        )
        if proc.returncode == 0:
            return True, 1
        log.info("lossless rotate not possible for %s (%s); using Orientation tag", it.rel_path, proc.stderr[:200])
    shutil.copyfile(src, tmp)
    return False, ORIENTATION_FROM_ROT[total]


def write_copy(et: ExifTool, root: Path, it: ExportItem, tmp: Path, dest: Path, tz: str) -> bool:
    """Write one embedded-metadata copy of an original to dest (through tmp). Returns whether the
    rotation was baked into the pixels (otherwise the Orientation tag carries it)."""
    baked, orient = _bake_rotation(root / it.rel_path, tmp, it)
    args = tag_args(it, tz, dest.suffix.lower())
    if orient is not None:
        args.insert(0, f"-Orientation#={orient}")
    args.append(f"-XMP-shoebox:RotationBaked={'True' if baked else 'False'}")
    if baked:
        args += region_args(it, it.rotation, _dims(it, it.rotation))
    else:
        raw = -ROT_FROM_ORIENTATION.get(it.exif_orientation, 0)
        args += region_args(it, raw, _dims(it, raw))
    et.write(tmp, ["-charset", "iptc=UTF8", *args])
    os.replace(tmp, dest)
    return baked


def run_export(ctx: JobContext = NULL_CTX, sidecars: bool = True) -> dict:
    settings = get_settings()
    root = settings.photos_root
    out_root = settings.backup_dir / "export"
    side_root = settings.backup_dir / "sidecars"
    index_path = out_root / "export-index.json"
    out_root.mkdir(parents=True, exist_ok=True)
    old_index: dict = json.loads(index_path.read_text()) if index_path.exists() else {}

    with session_scope() as s:
        plan = build_plan(s)

    ctx.progress(0, len(plan), "verifying originals before export")
    fix = run_fixity(ctx, photo_ids=[it.photo_id for it in plan])
    bad = set(fix["changed"]) | set(fix["missing"])

    new_index: dict = {}
    written = skipped_same = 0
    failed: list[dict] = []
    not_baked: list[str] = []
    with ExifTool() as et:
        for i, it in enumerate(plan):
            ctx.check_cancel()
            if i % 10 == 0:
                ctx.progress(i, len(plan), f"exporting {it.rel_path}")
            key = str(it.photo_id)
            prev = old_index.get(key)
            # On any failure below, the last good copy stays (and stays in the index).
            keep_prev = prev is not None and (out_root / prev["path"]).exists()
            if it.rel_path in bad:
                failed.append({"path": it.rel_path, "error": "original failed fixity check"})
                if keep_prev:
                    new_index[key] = prev
                continue
            name, sig = it.export_name(), it.signature()
            if prev and prev["sig"] == sig and (out_root / prev["path"]).exists():
                new_index[str(it.photo_id)] = prev
                skipped_same += 1
                continue
            dest = out_root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.tmp{dest.suffix}")
            try:
                baked = write_copy(et, root, it, tmp, dest, settings.export_tz_offset)
                new_index[key] = {"path": name, "sig": sig}
                if not baked and it.rotation:
                    not_baked.append(it.rel_path)
                if sidecars:
                    _write_sidecar(et, dest, side_root / f"{it.rel_path}.xmp", it)
                written += 1
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                log.warning("export failed for %s: %s", it.rel_path, exc)
                failed.append({"path": it.rel_path, "error": str(exc)})
                if key in new_index:
                    new_index[key]["sig"] = ""  # the copy was written but its sidecar wasn't: redo next time
                elif keep_prev:
                    new_index[key] = prev

    # Remove files from earlier exports that moved or dropped out (only ones we wrote).
    removed = 0
    for pid, entry in old_index.items():
        if new_index.get(pid, {}).get("path") != entry["path"]:
            (out_root / entry["path"]).unlink(missing_ok=True)
            removed += 1
    atomic_write(index_path, json.dumps(new_index, indent=1, sort_keys=True))
    return {
        "planned": len(plan),
        "undated": sum(not it.dated for it in plan),
        "written": written,
        "unchanged": skipped_same,
        "removed_stale": removed,
        "failed": failed,
        "rotation_tag_only": not_baked,
        # Cities that couldn't be put on the map (unknown, misspelt, or ambiguous without a state).
        "no_map_location": sorted({place_label(it) for it in plan if it.city and it.gps is None}),
        "fixity": {k: fix[k] for k in ("checked", "changed", "missing")},
    }


def _write_sidecar(et: ExifTool, exported: Path, side: Path, it: ExportItem) -> None:
    """XMP sidecar describing the *original* (rotation expressed as a tag)."""
    side.parent.mkdir(parents=True, exist_ok=True)
    side.unlink(missing_ok=True)
    base = ROT_FROM_ORIENTATION.get(it.exif_orientation, 0)
    orient = ORIENTATION_FROM_ROT[(base + it.rotation) % 360]
    out, err = et.execute(
        "-tagsFromFile", str(exported), "-xmp:all",
        f"-XMP-tiff:Orientation#={orient}",
        "-XMP-shoebox:RotationBaked=False",
        # regions describe the original's raw pixels (its Orientation tag rotates them for display)
        *region_args(it, -base, _dims(it, -base)),
        "-o", str(side), str(exported),
    )
    if not side.exists():
        raise RuntimeError(f"sidecar not written: {out} {' '.join(err)}")
