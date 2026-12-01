"""Export of chosen photos to a folder the browser picks (or a zip).

The copies are the same embedded-metadata copies the backup export writes (export.write_copy), but
nothing is written to the backup folder: each copy is built on request in a temp folder and sent to
the browser, which saves it wherever the person chose. Originals are only read.

A selection's plan is kept for an hour under a token, so every copy comes from the plan the
browser was given, and building the whole library's plan happens once per export, not per file.
"""

from __future__ import annotations

import logging
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlmodel import select

from .backup import run_fixity
from .config import CURRENT_COLLECTION, get_settings
from .db import session_scope
from .exif import ExifTool
from .export import ExportItem, build_plan, write_copy
from .jobs_ctx import NULL_CTX
from .models import Photo

log = logging.getLogger(__name__)

SELECTION_TTL = 3600.0  # seconds a selection's token stays usable
NOT_FOUND = "no longer in the library"
DUPLICATE = "a duplicate: the copy kept from its group is exported instead"
CHANGED = "the original file has changed since it was added, so it isn't copied"


class SelectionGone(LookupError):
    """The token is unknown or expired, or belongs to another collection."""


@dataclass
class _Selection:
    created: float
    collection: str
    items: dict[int, ExportItem]


_lock = threading.Lock()
_selections: dict[str, _Selection] = {}


@dataclass
class Started:
    token: str
    files: list[dict]  # {"photo_id", "path"}: the folder path (year/ or undated/) and file name for each copy
    skipped: list[dict]  # {"photo_id", "name" (the file's name, "" if unknown), "reason"}


def start(photo_ids: list[int]) -> Started:
    """Plan the copies for these photos, after checking their originals against the recorded hashes."""
    wanted = list(dict.fromkeys(photo_ids))
    with session_scope() as s:
        plan = {it.photo_id: it for it in build_plan(s)}
        left_out = [i for i in wanted if i not in plan]
        rows = {p.id: p for p in s.exec(select(Photo).where(Photo.id.in_(left_out))).all()} if left_out else {}
        skipped = [
            {
                "photo_id": i,
                "name": PurePosixPath(rows[i].rel_path).name if i in rows else "",
                # Not in the plan but still here and not missing: a duplicate whose group keeps another copy.
                "reason": DUPLICATE if i in rows and not rows[i].missing and rows[i].dup_group_id is not None else NOT_FOUND,
            }
            for i in left_out
        ]
    chosen = [plan[i] for i in wanted if i in plan]
    fix = run_fixity(NULL_CTX, photo_ids=[it.photo_id for it in chosen])
    bad = set(fix["changed"]) | set(fix["missing"])  # rel paths
    items: dict[int, ExportItem] = {}
    for it in chosen:
        if it.rel_path in bad:
            skipped.append({"photo_id": it.photo_id, "name": PurePosixPath(it.rel_path).name, "reason": CHANGED})
        else:
            items[it.photo_id] = it
    token = secrets.token_urlsafe(18)
    now = time.monotonic()
    with _lock:
        for key in [k for k, v in _selections.items() if now - v.created > SELECTION_TTL]:
            del _selections[key]
        _selections[token] = _Selection(now, CURRENT_COLLECTION.get(), items)
    files = [{"photo_id": it.photo_id, "path": it.export_name()} for it in items.values()]
    return Started(token, files, skipped)


def _items(token: str) -> dict[int, ExportItem]:
    with _lock:
        sel = _selections.get(token)
    if sel is None or time.monotonic() - sel.created > SELECTION_TTL or sel.collection != CURRENT_COLLECTION.get():
        raise SelectionGone(token)
    return sel.items


def copy(token: str, photo_id: int) -> Path:
    """Build one copy in a new temp folder; the caller removes the folder when it's sent."""
    it = _items(token).get(photo_id)
    if it is None:
        raise SelectionGone(f"{photo_id} is not in this selection")
    settings = get_settings()
    folder = Path(tempfile.mkdtemp(prefix="shoebox-copy-"))
    dest = folder / Path(it.export_name()).name
    tmp = folder / f".{dest.name}.tmp{dest.suffix}"
    with ExifTool() as et:
        write_copy(et, settings.photos_root, it, tmp, dest, settings.export_tz_offset)
    return dest


def zip_all(token: str) -> Path:
    """Every copy in one zip (arranged in the same folders); copies that fail are listed in FAILED.txt."""
    items = _items(token)
    settings = get_settings()
    folder = Path(tempfile.mkdtemp(prefix="shoebox-zip-"))
    out = folder / "shoebox-export.zip"
    failed: list[str] = []
    with ExifTool() as et, zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
        for it in items.values():
            name = it.export_name()
            dest = folder / Path(name).name
            tmp = folder / f".{dest.name}.tmp{dest.suffix}"
            try:
                write_copy(et, settings.photos_root, it, tmp, dest, settings.export_tz_offset)
                zf.write(dest, arcname=name)
            except Exception as exc:  # one bad file doesn't stop the rest
                log.warning("export of %s failed: %s", it.rel_path, exc)
                failed.append(f"{name}: {exc}")
            finally:
                dest.unlink(missing_ok=True)
                tmp.unlink(missing_ok=True)
        if failed:
            zf.writestr("FAILED.txt", "\n".join(failed) + "\n")
    return out


def discard(path: Path) -> None:
    shutil.rmtree(path.parent, ignore_errors=True)
