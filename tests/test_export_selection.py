import hashlib
import io
import zipfile

from conftest import api_client
from sqlmodel import select

from shoebox import export_selection
from shoebox.db import session_scope
from shoebox.ingest import run_ingest
from shoebox.models import Photo


def _ids_by_path():
    with session_scope() as s:
        return {p.rel_path: p.id for p in s.exec(select(Photo)).all()}


def _digests(root):
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*.jpg")}


def test_selected_copies_are_built_and_the_originals_are_untouched(album_tree, env):
    run_ingest()
    ids = _ids_by_path()
    chosen = [ids["Album 1980s/IMG_0001.jpg"], ids["Album 1990s/scan 2.jpg"]]
    before = _digests(env.photos_root)
    with api_client() as client:
        r = client.post("/api/export/selections", json={"photo_ids": chosen + [999999]})
        assert r.status_code == 200
        body = r.json()
        assert sorted(f["photo_id"] for f in body["files"]) == sorted(chosen)
        assert body["skipped"] == [{"photo_id": 999999, "name": "", "reason": export_selection.NOT_FOUND}]
        for f in body["files"]:
            copy = client.get(f"/api/export/selections/{body['token']}/photos/{f['photo_id']}")
            assert copy.status_code == 200
            assert copy.content[:2] == b"\xff\xd8"  # a JPEG
        z = client.get(f"/api/export/selections/{body['token']}/zip")
        assert z.status_code == 200
        names = set(zipfile.ZipFile(io.BytesIO(z.content)).namelist())
        assert names == {f["path"] for f in body["files"]}
    assert _digests(env.photos_root) == before
    assert not (env.backup_dir / "export").exists()  # nothing written to the backup folder


def test_unknown_or_expired_token_is_not_found(album_tree, env):
    with api_client() as client:
        assert client.get("/api/export/selections/nope/photos/1").status_code == 404
        assert client.get("/api/export/selections/nope/zip").status_code == 404
