"""Place names (location, country, state, city): photos point at names by id, typed names match
whatever their capitals, and renaming or merging a name fixes every photo at once (undoably)."""
import json

from sqlalchemy import text

from conftest import api_client
from shoebox import db
from shoebox.db import get_engine
from shoebox.ingest import run_ingest


def _three(c):
    return [p["id"] for p in c.get("/api/photos").json()["items"][:3]]


def _names(c, kind):
    return {n["name"]: n for n in c.get("/api/place-names", params={"kind": kind}).json()}


def test_a_typed_name_matches_whatever_its_capitals(album_tree, env):
    run_ingest()
    with api_client() as c:
        a, b, _ = _three(c)
        c.patch("/api/photos", json={"ids": [a], "location": "Cape Cod", "state": "Massachusetts"})
        c.patch("/api/photos", json={"ids": [b], "location": "  cape   COD ", "state": "massachusetts"})
        assert c.get(f"/api/photos/{b}").json()["location"] == "Cape Cod"  # the existing name
        assert c.get("/api/locations").json() == ["Cape Cod"]
        assert {n: x["photos"] for n, x in _names(c, "location").items()} == {"Cape Cod": 2}
        assert {n: x["photos"] for n, x in _names(c, "state").items()} == {"Massachusetts": 2}


def test_renaming_fixes_every_photo_and_undo_takes_it_back(album_tree, env):
    run_ingest()
    with api_client() as c:
        a, b, _ = _three(c)
        c.patch("/api/photos", json={"ids": [a, b], "state": "Massachusets", "city": "Salem"})
        wrong = _names(c, "state")["Massachusets"]
        r = c.patch(f"/api/place-names/{wrong['id']}", json={"name": " Massachusetts "})
        assert r.status_code == 200 and r.json()["name"]["name"] == "Massachusetts"
        assert {c.get(f"/api/photos/{i}").json()["state"] for i in (a, b)} == {"Massachusetts"}
        assert c.get("/api/places").json()[0]["state"] == "Massachusetts"
        # Only the capitals: still the same name, just written differently.
        c.patch(f"/api/place-names/{wrong['id']}", json={"name": "MASSACHUSETTS"})
        assert c.get(f"/api/photos/{a}").json()["state"] == "MASSACHUSETTS"
        c.post("/api/undo", json={})
        c.post("/api/undo", json={})
        assert c.get(f"/api/photos/{a}").json()["state"] == "Massachusets"
        assert c.patch(f"/api/place-names/{wrong['id']}", json={"name": "  "}).status_code == 422


def test_renaming_onto_another_name_merges_them_when_asked(album_tree, env):
    run_ingest()
    with api_client() as c:
        a, b, d = _three(c)
        c.patch("/api/photos", json={"ids": [a, b], "location": "Grandma's farm"})
        c.patch("/api/photos", json={"ids": [d], "location": "Grandmas farm"})
        typo = _names(c, "location")["Grandmas farm"]
        r = c.patch(f"/api/place-names/{typo['id']}", json={"name": "grandma's FARM"})
        assert r.status_code == 409
        assert r.json()["detail"]["merge_into"]["name"] == "Grandma's farm"
        assert r.json()["detail"]["merge_into"]["photos"] == 2
        r = c.patch(f"/api/place-names/{typo['id']}", json={"name": "grandma's FARM", "merge": True})
        assert r.status_code == 200 and r.json()["name"] == {**r.json()["name"], "name": "Grandma's farm", "photos": 3}
        assert list(_names(c, "location")) == ["Grandma's farm"]
        assert c.get(f"/api/photos/{d}").json()["location"] == "Grandma's farm"
        c.post("/api/undo", json={})  # both names back, each on its own photos
        assert {n: x["photos"] for n, x in _names(c, "location").items()} == {"Grandma's farm": 2, "Grandmas farm": 1}
        assert c.get(f"/api/photos/{d}").json()["location"] == "Grandmas farm"


def test_only_a_name_no_photo_has_can_be_removed(album_tree, env):
    run_ingest()
    with api_client() as c:
        a, _, _ = _three(c)
        c.patch("/api/photos", json={"ids": [a], "country": "Portugal"})
        pt = _names(c, "country")["Portugal"]
        assert c.delete(f"/api/place-names/{pt['id']}").status_code == 409
        c.patch("/api/photos", json={"ids": [a], "country": ""})
        assert _names(c, "country")["Portugal"]["photos"] == 0
        assert c.delete(f"/api/place-names/{pt['id']}").status_code == 200
        assert _names(c, "country") == {}
        c.post("/api/undo", json={})
        assert "Portugal" in _names(c, "country")


def test_migration_moves_text_to_names_and_keeps_old_undos_working(album_tree, env):
    from alembic import command

    run_ingest()
    command.downgrade(db.alembic_config(), "f1a3c5e7b9d2")  # before place names: text on photos
    with get_engine().begin() as conn:
        ids = [r[0] for r in conn.execute(text("SELECT id FROM photo ORDER BY id LIMIT 3"))]
        conn.execute(text("UPDATE photo SET location='Cape Cod', city='Salem' WHERE id IN (:a, :b)"), {"a": ids[0], "b": ids[1]})
        conn.execute(text("UPDATE photo SET location='cape cod' WHERE id = :c"), {"c": ids[2]})
        # An edit made before the upgrade: Salem → (nothing) on the first photo, undone later.
        conn.execute(text("INSERT INTO editbatch (id, ts, description, actor, undone) VALUES ('old', '2026-11-01 10:00:00', 'place', 'user', 0)"))
        conn.execute(text("INSERT INTO edit (batch_id, entity, entity_id, field, old, new) VALUES ('old', 'photo', :p, 'city', :o, :n)"),
                     {"p": ids[0], "o": json.dumps("Salem"), "n": json.dumps(None)})
        conn.execute(text("UPDATE photo SET city=NULL WHERE id = :a"), {"a": ids[0]})
    command.upgrade(db.alembic_config(), "head")
    with api_client() as c:
        assert {c.get(f"/api/photos/{i}").json()["location"] for i in ids} == {"Cape Cod"}  # most photos' spelling
        assert _names(c, "location")["Cape Cod"]["photos"] == 3
        assert c.get(f"/api/photos/{ids[1]}").json()["city"] == "Salem"
        r = c.post("/api/undo", json={"batch_id": "old"}).json()
        assert r["undone"], r
        assert c.get(f"/api/photos/{ids[0]}").json()["city"] == "Salem"
        assert _names(c, "city")["Salem"]["photos"] == 2
    command.downgrade(db.alembic_config(), "f1a3c5e7b9d2")  # and back: text again
    with get_engine().connect() as conn:
        assert {r[0] for r in conn.execute(text("SELECT location FROM photo WHERE id IN (:a, :b, :c)"), {"a": ids[0], "b": ids[1], "c": ids[2]})} == {"Cape Cod"}
