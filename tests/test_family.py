"""Family relationships: stated either way round, read both ways, and what follows for certain."""

import pytest

from shoebox import family
from shoebox.family import FamilyConflict, build, relatives


def rel(fam, x):
    return {r.person_id: (r.relation, r.relationship_id is not None, r.via) for r in relatives(fam, x)}


# People: 1 Grace, 2 Frank (parents), 3 Owen, 4 Lily, 5 Milo (children), 6 Irene (Grace's mother),
# 7 Nora (Grace's sister), 8 Nora's child, 9 Owen's spouse, 10 Owen's child.

def test_full_siblings_share_a_parent_stated_on_one():
    fam = build([("sibling", 3, 4, 1), ("parent", 1, 3, 2)])
    assert rel(fam, 4)[1] == ("Parent", False, 3)  # worked out, through Owen
    assert rel(fam, 1)[4] == ("Child", False, 3)
    assert rel(fam, 1)[3] == ("Child", True, None)  # stated as Grace → Owen, read from Grace's side


def test_full_siblings_of_full_siblings_and_same_two_parents():
    fam = build([("sibling", 3, 4, 1), ("sibling", 4, 5, 2), ("parent", 1, 5, 3), ("parent", 2, 3, 4)])
    for kid in (3, 4, 5):
        assert family.Family.parents_of(fam, kid) == {1, 2}
    assert rel(fam, 3)[5][0] == "Sibling"
    # Two people with the same two parents, never said to be siblings, are full siblings.
    fam = build([("parent", 1, 3, 1), ("parent", 2, 3, 2), ("parent", 1, 4, 3), ("parent", 2, 4, 4)])
    assert rel(fam, 3)[4] == ("Sibling", False, 1)


def test_half_siblings_and_unknown_siblings():
    # One shared parent, both with two known parents: half-siblings.
    fam = build([("parent", 1, 3, 1), ("parent", 2, 3, 2), ("parent", 1, 4, 3), ("parent", 9, 4, 4)])
    assert rel(fam, 3)[4][0] == "Half-sibling"
    # One shared parent, the other unknown: siblings, not known which kind.
    fam = build([("parent", 1, 3, 1), ("parent", 1, 4, 2)])
    assert rel(fam, 3)[4] == ("Sibling (half or full)", False, 1)


def test_extended_family_is_worked_out():
    fam = build([
        ("sibling", 3, 4, 1), ("parent", 1, 3, 2), ("parent", 6, 1, 3), ("sibling", 1, 7, 4),
        ("parent", 7, 8, 5), ("spouse", 3, 9, 6), ("parent", 3, 10, 7),
    ])
    owen, lily, irene, grace = rel(fam, 3), rel(fam, 4), rel(fam, 6), rel(fam, 1)
    assert owen[6] == ("Grandparent", False, 1)
    assert owen[7] == ("Aunt or uncle", False, 1)
    assert owen[8] == ("First cousin", False, 7)
    assert lily[6][0] == "Grandparent" and lily[10][0] == "Niece or nephew"
    assert irene[3][0] == "Grandchild" and irene[10][0] == "Great-grandchild"
    assert rel(fam, 10)[6][0] == "Great-grandparent"
    assert rel(fam, 9)[1][0] == "Parent-in-law" and rel(fam, 9)[4][0] == "Sibling-in-law"
    assert grace[9][0] == "Child-in-law"


@pytest.mark.parametrize("rows, why", [
    ([("sibling", 3, 4, 1), ("parent", 1, 3, 2), ("parent", 2, 3, 3), ("parent", 6, 4, 4)], "too_many_parents"),
    ([("parent", 1, 3, 1), ("parent", 3, 1, 2)], "own_ancestor"),
    ([("parent", 1, 3, 1), ("parent", 3, 6, 2), ("parent", 6, 1, 3)], "own_ancestor"),
    ([("half_sibling", 3, 4, 1), ("sibling", 3, 4, 2)], "half_and_full"),
    ([("parent", 1, 3, 1), ("parent", 1, 4, 2), ("parent", 3, 4, 3)], "parent_and_sibling"),
    ([("parent", 1, 3, 1), ("spouse", 1, 3, 2)], "parent_and_spouse"),
])
def test_impossible_families_are_refused(rows, why):
    with pytest.raises(FamilyConflict) as err:
        build(rows)
    assert err.value.args[0][0] == why


def test_family_api_both_ways_undo_merge_and_backup(album_tree, env):
    from conftest import api_client
    from shoebox.backup import build_truth
    from shoebox.ingest import run_ingest

    run_ingest()
    with api_client() as c:
        new = lambda n: c.post("/api/people", json={"name": n}).json()["id"]  # noqa: E731
        grace, owen, lily = new("Grace"), new("Owen"), new("Lily")
        assert c.post(f"/api/people/{owen}/family", json={"relation": "sibling", "other_id": lily}).status_code == 200
        got = c.post(f"/api/people/{owen}/family", json={"relation": "parent", "other_id": grace}).json()
        assert [(r["name"], r["relation"]) for r in got["relatives"]] == [("Grace", "Parent"), ("Lily", "Sibling")]
        # Read from the other side, and worked out for the sibling.
        fam = lambda pid: {r["name"]: r for r in c.get(f"/api/people/{pid}/family").json()["relatives"]}  # noqa: E731
        assert fam(grace)["Owen"]["relation"] == "Child" and fam(grace)["Owen"]["relationship_id"]
        assert fam(lily)["Grace"] == {**fam(lily)["Grace"], "relation": "Parent", "relationship_id": None, "via_name": "Owen"}

        # A new person by name, in one undoable step with the relationship.
        got = c.post(f"/api/people/{grace}/family", json={"relation": "parent", "name": "Irene"}).json()
        assert "Irene" in {r["name"] for r in got["relatives"]}
        assert fam(lily)["Irene"]["relation"] == "Grandparent"
        c.post("/api/undo", json={})
        assert "Irene" not in {p["name"] for p in c.get("/api/people").json()}

        # Refused, saying why; set twice; yourself.
        frank, hugo, theo = new("Frank"), new("Hugo"), new("Theo")
        c.post(f"/api/people/{lily}/family", json={"relation": "parent", "other_id": frank})
        r = c.post(f"/api/people/{owen}/family", json={"relation": "parent", "other_id": hugo})
        assert r.status_code == 409 and "full siblings, so they'd have 3 parents" in r.json()["detail"]
        assert c.post(f"/api/people/{grace}/family", json={"relation": "child", "other_id": owen}).status_code == 409
        assert c.post(f"/api/people/{owen}/family", json={"relation": "spouse", "other_id": owen}).status_code == 409

        # Removing the stated fact removes what followed from it.
        rid = fam(owen)["Lily"]["relationship_id"]
        assert c.delete(f"/api/relationships/{rid}").status_code == 200
        assert "Grace" not in fam(lily) and fam(lily)["Frank"]["relation"] == "Parent"
        c.post("/api/undo", json={})
        assert fam(lily)["Grace"]["relation"] == "Parent"

        with __import__("shoebox.db", fromlist=["session_scope"]).session_scope():
            truth = build_truth()
        assert ["parent", "Grace", "Owen"] in truth["relationships"]

        # Merging Theo into Owen: Theo's relationships become Owen's.
        c.post(f"/api/people/{theo}/family", json={"relation": "spouse", "other_id": hugo})
        c.post(f"/api/people/{theo}/merge", json={"into_id": owen})
        assert fam(owen)["Hugo"]["relation"] == "Spouse"


def test_explicit_extended_relations_are_used_and_spread():
    # Irene stated as Owen's grandparent: his full sibling Lily has her too.
    fam = build([("grandparent", 6, 3, 1), ("sibling", 3, 4, 2)])
    assert rel(fam, 4)[6] == ("Grandparent", False, 3)
    assert next(r for r in relatives(fam, 4) if r.person_id == 6).confirm == ["grandparent"]
    # A stated aunt is shared by full siblings, and her child is their cousin.
    fam = build([("aunt_uncle", 7, 3, 1), ("sibling", 3, 4, 2), ("parent", 7, 8, 3)])
    assert rel(fam, 4)[7][0] == "Aunt or uncle" and rel(fam, 4)[8][0] == "First cousin"
    assert rel(fam, 8)[7][0] == "Parent"
    # A stated cousin is a cousin of the other's full siblings.
    fam = build([("cousin", 3, 8, 1), ("sibling", 3, 4, 2)])
    assert rel(fam, 8)[4] == ("First cousin", False, 3)
    # Generations add up through stated grandparents: a grandparent's parent, a grandchild's child.
    fam = build([("grandparent", 6, 3, 1), ("parent", 11, 6, 2), ("parent", 3, 10, 3)])
    assert rel(fam, 3)[11][0] == "Great-grandparent" and rel(fam, 10)[6][0] == "Great-grandparent"
    assert rel(fam, 10)[11][0] == "Great-great-grandparent" and relatives(fam, 10)[-1].confirm == []


def test_a_grandparent_is_placed_when_only_one_parent_can_take_them():
    # Owen's parents are Grace and Frank; Grace's two parents are known and Irene isn't one,
    # so Irene, Owen's grandparent, is Frank's parent.
    rows = [("parent", 1, 3, 1), ("parent", 2, 3, 2), ("parent", 12, 1, 3), ("parent", 13, 1, 4), ("grandparent", 6, 3, 5)]
    assert rel(build(rows), 2)[6] == ("Parent", False, 3)
    with pytest.raises(FamilyConflict):  # nowhere left for her
        build(rows + [("parent", 14, 2, 6), ("parent", 15, 2, 7)])


def test_confirming_keeps_a_relation_when_its_source_goes(album_tree, env):
    from conftest import api_client
    from shoebox.ingest import run_ingest

    run_ingest()
    with api_client() as c:
        new = lambda n: c.post("/api/people", json={"name": n}).json()["id"]  # noqa: E731
        irene, grace, owen = new("Irene"), new("Grace"), new("Owen")
        c.post(f"/api/people/{grace}/family", json={"relation": "parent", "other_id": irene})
        c.post(f"/api/people/{owen}/family", json={"relation": "parent", "other_id": grace})
        fam = lambda pid: {r["name"]: r for r in c.get(f"/api/people/{pid}/family").json()["relatives"]}  # noqa: E731
        worked_out = fam(owen)["Irene"]
        assert (worked_out["relation"], worked_out["relationship_id"], worked_out["confirm"]) == ("Grandparent", None, ["grandparent"])
        c.post(f"/api/people/{owen}/family", json={"relation": "grandparent", "other_id": irene})
        assert fam(owen)["Irene"]["relationship_id"] and fam(owen)["Irene"]["confirm"] == []
        c.delete(f"/api/relationships/{fam(grace)['Irene']['relationship_id']}")
        assert fam(owen)["Irene"]["relation"] == "Grandparent"  # confirmed: still there
        assert "Irene" not in fam(grace)
