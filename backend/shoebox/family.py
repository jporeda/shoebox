"""Family relationships between people.

Only what someone states is stored (Relationship rows), each fact once so it reads both ways
(Grace, Owen's parent, is Grace whose child is Owen). Any relation can be stated: parent,
grandparent, great-grandparent, spouse, sibling, half-sibling, aunt or uncle, cousin,
parent-in-law, sibling-in-law (and their other sides: child, niece or nephew, …).

Everything that follows for certain from all of those together is worked out each time, never
stored, so taking a stated fact away takes away what came from it. A worked-out relation can be
confirmed, which states it: it then stays whatever happens to the facts it came from.

What follows for certain:
- full siblings have the same parents, so the same grandparents and further back, the same aunts
  and uncles, and the same cousins; full siblings of full siblings are full siblings;
- the same two parents make full siblings; two known parents each, exactly one shared, make
  half-siblings; one shared parent otherwise makes siblings, not known which kind;
- generations add up: a parent's parent is a grandparent, a grandparent's parent a
  great-grandparent, a grandchild's child a great-grandchild, and so on;
- a parent's sibling is an aunt or uncle; an aunt or uncle's child is a first cousin;
- a spouse's parents are parents-in-law, a child's spouse a child-in-law, and a spouse's sibling
  or a sibling's spouse a sibling-in-law.

(Aunts, uncles and cousins are by blood here: an aunt is a parent's sibling.)

A fact that would make the family impossible (a third parent, someone their own ancestor, a
sibling who is also a parent) is refused with a FamilyConflict saying why.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Literal, Optional

from sqlmodel import Session, select

from . import editlog
from .models import Person, Relationship

# What the other person is to this one, as a person picks it.
Relation = Literal[
    "parent", "child", "grandparent", "grandchild", "great_grandparent", "great_grandchild",
    "spouse", "sibling", "half_sibling", "aunt_uncle", "niece_nephew", "cousin",
    "parent_in_law", "child_in_law", "sibling_in_law",
]
# Stored kinds: directional ones have a as the older side (the parent, the aunt); symmetric ones
# have the lower id first.
SYMMETRIC = {"spouse", "sibling", "half_sibling", "cousin", "sibling_in_law"}
# relation → (stored kind, True if the other person is a)
_ROW = {
    "parent": ("parent", True), "child": ("parent", False),
    "grandparent": ("grandparent", True), "grandchild": ("grandparent", False),
    "great_grandparent": ("great_grandparent", True), "great_grandchild": ("great_grandparent", False),
    "aunt_uncle": ("aunt_uncle", True), "niece_nephew": ("aunt_uncle", False),
    "parent_in_law": ("parent_in_law", True), "child_in_law": ("parent_in_law", False),
}
# Fact keys used while working things out, from the stored kinds.
_FACT = {"parent": "parent", "spouse": "spouse", "sibling": "full", "half_sibling": "half",
         "aunt_uncle": "aunt", "cousin": "cousin", "parent_in_law": "pil", "sibling_in_law": "sil"}
_GENERATIONS = {"grandparent": 2, "great_grandparent": 3}
MAX_GENERATIONS = 12


class FamilyConflict(ValueError):
    pass


def stated_row(person_id: int, other_id: int, relation: Relation) -> tuple[str, int, int]:
    """(kind, a, b) as stored."""
    if relation in _ROW:
        kind, other_is_a = _ROW[relation]
        return (kind, other_id, person_id) if other_is_a else (kind, person_id, other_id)
    a, b = sorted((person_id, other_id))
    return relation, a, b


def fact_of(kind: str, a: int, b: int) -> tuple:
    """A stored row as a fact key: ("parent", a, b), ("anc", a, b, generations), ("full", a, b), …"""
    if kind in _GENERATIONS:
        return ("anc", a, b, _GENERATIONS[kind])
    return (_FACT[kind], a, b)


def row_of(fact: tuple) -> Optional[tuple[str, int, int]]:
    """A fact key as a row that can be stored (confirming it), or None (too many generations back)."""
    if fact[0] == "anc":
        kind = {2: "grandparent", 3: "great_grandparent"}.get(fact[3])
        return (kind, fact[1], fact[2]) if kind else None
    if fact[0] == "sib":
        return None  # siblings, not known which kind: confirmed as one or the other
    kind = {v: k for k, v in _FACT.items()}[fact[0]]
    return (kind, fact[1], fact[2])


@dataclass
class Family:
    """Stated facts and everything that follows. facts maps each to who it came through (None if
    stated); stated maps stated facts to their Relationship id."""

    facts: dict[tuple, Optional[int]] = field(default_factory=dict)
    stated: dict[tuple, Optional[int]] = field(default_factory=dict)

    def parents_of(self, x: int) -> set[int]:
        return {f[1] for f in self.facts if f[0] == "parent" and f[2] == x}

    def children_of(self, x: int) -> set[int]:
        return {f[2] for f in self.facts if f[0] == "parent" and f[1] == x}

    def _pairs(self, kinds: tuple[str, ...], x: int) -> set[int]:
        return {f[2] if f[1] == x else f[1] for f in self.facts if f[0] in kinds and x in (f[1], f[2])}

    def full_of(self, x: int) -> set[int]:
        return self._pairs(("full",), x)

    def siblings_of(self, x: int) -> set[int]:
        """Siblings of any kind: full, half, or sharing a parent."""
        return self._pairs(("full", "half", "sib"), x)

    def spouses_of(self, x: int) -> set[int]:
        return self._pairs(("spouse",), x)


def _sym(kind: str, a: int, b: int) -> tuple:
    return (kind, *sorted((a, b)))


def build(rows: Iterable[tuple[str, int, int, Optional[int]]]) -> Family:
    """The family from stated (kind, a, b, row id) facts; raises FamilyConflict if it can't be."""
    fam = Family()
    for kind, a, b, rid in rows:
        if a == b:
            raise FamilyConflict("someone can't be related to themselves")
        key = fact_of(kind, a, b)
        fam.stated[key] = rid
        fam.facts[key] = None
    facts = fam.facts

    def learn(key: tuple, via: Optional[int]) -> bool:
        if key[1] == key[2] or key in facts:
            return False
        facts[key] = via
        return True

    changed = True
    while changed:
        changed = False
        # Full siblings: whole groups (full siblings of full siblings).
        group_of: dict[int, set[int]] = {}
        for f in [f for f in facts if f[0] == "full"]:
            merged = group_of.get(f[1], {f[1]}) | group_of.get(f[2], {f[2]})
            for m in merged:
                group_of[m] = merged
        groups = {id(g): g for g in group_of.values()}.values()
        for g in groups:
            members = sorted(g)
            for i, a in enumerate(members):
                for b in members[i + 1:]:
                    changed |= learn(("full", a, b), next(m for m in members if m not in (a, b)) if len(members) > 2 else None)
            # They share parents, ancestors, aunts and uncles, and cousins.
            together = set().union(*(fam.parents_of(m) for m in g))
            if len(together) > 2:
                raise FamilyConflict(("too_many_parents", members, sorted(together)))
            for f in [f for f in facts if f[0] in ("parent", "anc", "aunt") and f[2] in g]:
                for m in g - {f[2]}:
                    changed |= learn((f[0], f[1], m, *f[3:]), f[2])
            for f in [f for f in facts if f[0] == "cousin" and (f[1] in g or f[2] in g)]:
                inside, outside = (f[1], f[2]) if f[1] in g else (f[2], f[1])
                for m in g - {inside}:
                    changed |= learn(_sym("cousin", m, outside), inside)
        # The same two parents: full siblings.
        by_parents: dict[frozenset, list[int]] = {}
        for c in {f[2] for f in facts if f[0] == "parent"}:
            ps = fam.parents_of(c)
            if len(ps) > 2:
                raise FamilyConflict(("too_many_parents", [c], sorted(ps)))
            if len(ps) == 2:
                by_parents.setdefault(frozenset(ps), []).append(c)
        for ps, kids in by_parents.items():
            for i, a in enumerate(kids):
                for b in kids[i + 1:]:
                    changed |= learn(_sym("full", a, b), min(ps))
        # Generations add up.
        down = [(f[1], f[2], 1 if f[0] == "parent" else f[3]) for f in facts if f[0] in ("parent", "anc")]
        by_top: dict[int, list[tuple[int, int]]] = {}
        for a, b, n in down:
            by_top.setdefault(a, []).append((b, n))
        for a, b, n in down:
            for c, m in by_top.get(b, []):
                if c == a:
                    raise FamilyConflict(("own_ancestor", [a], []))
                if n + m <= MAX_GENERATIONS:
                    changed |= learn(("anc", a, c, n + m), b)
        # A grandparent is a parent's parent: with both parents known, and one of them with both
        # their parents known and the grandparent not one, it's the other parent's parent.
        for f in [f for f in facts if f[0] == "anc" and f[3] == 2]:
            g, x = f[1], f[2]
            ps = fam.parents_of(x)
            if g in {gp for p in ps for gp in fam.parents_of(p)} or len(ps) != 2:
                continue
            open_ = [p for p in ps if len(fam.parents_of(p)) < 2]
            if not open_:
                raise FamilyConflict(("grandparent_does_not_fit", [g, x], sorted(ps)))
            if len(open_) == 1:
                changed |= learn(("parent", g, open_[0]), x)
        # A shared parent: siblings, of some kind.
        for c in {f[2] for f in facts if f[0] == "parent"}:
            for p in fam.parents_of(c):
                for k in fam.children_of(p) - {c}:
                    if _sym("full", c, k) not in facts and _sym("half", c, k) not in facts:
                        changed |= learn(_sym("sib", c, k), p)
        # A parent's sibling is an aunt or uncle; their child a first cousin.
        for c in {f[2] for f in facts if f[0] == "parent"}:
            for p in fam.parents_of(c):
                for s in fam.siblings_of(p):
                    changed |= learn(("aunt", s, c), p)
        for f in [f for f in facts if f[0] == "aunt"]:
            for k in fam.children_of(f[1]):
                changed |= learn(_sym("cousin", k, f[2]), f[1])
        # In-laws.
        for f in [f for f in facts if f[0] == "spouse"]:
            for x, sp in ((f[1], f[2]), (f[2], f[1])):
                for p in fam.parents_of(sp):
                    changed |= learn(("pil", p, x), sp)
                for s in fam.siblings_of(sp):
                    changed |= learn(_sym("sil", s, x), sp)
                    changed |= learn(_sym("sil", x, s), sp)
                for s in fam.siblings_of(x):
                    changed |= learn(_sym("sil", s, sp), x)

    # Two known parents each, exactly one shared: half-siblings, not "some kind".
    for f in [f for f in facts if f[0] == "sib"]:
        if ("full", f[1], f[2]) in facts or ("half", f[1], f[2]) in facts:
            del facts[f]  # known which kind since
            continue
        pa, pb = fam.parents_of(f[1]), fam.parents_of(f[2])
        if len(pa) == 2 and len(pb) == 2 and len(pa & pb) == 1:
            facts[("half", f[1], f[2])] = facts.pop(f)

    # Checks.
    for f in fam.facts:
        if f[0] == "half" and _sym("full", f[1], f[2]) in facts:
            raise FamilyConflict(("half_and_full", [f[1], f[2]], []))
        if f[0] == "parent":
            if f[1] in fam.siblings_of(f[2]):
                raise FamilyConflict(("parent_and_sibling", [f[1], f[2]], []))
            if f[1] in fam.spouses_of(f[2]):
                raise FamilyConflict(("parent_and_spouse", [f[1], f[2]], []))
    return fam


def load(s: Session, extra: Optional[tuple[str, int, int]] = None) -> Family:
    rows = [(r.kind, r.a_id, r.b_id, r.id) for r in s.exec(select(Relationship)).all()]
    if extra:
        rows.append((*extra, None))
    return build(rows)


@dataclass
class Relative:
    person_id: int
    relation: str  # "Parent", "Grandparent", "Aunt or uncle", …
    order: int  # closeness, for sorting
    relationship_id: Optional[int]  # the stated row, so it can be removed; None if worked out
    via: Optional[int]  # who a worked-out relation comes through
    confirm: list[str]  # relations it can be confirmed as (stated), from this person's side


def _greats(n: int, word: str) -> str:
    """Generations away: 2 → "Grandparent", 3 → "Great-grandparent", 4 → "Great-great-grandparent"."""
    text = "great-" * (n - 2) + "grand" + word
    return text[0].upper() + text[1:]


def _label(f: tuple, x: int) -> tuple[str, int, list[str]]:
    """What the other person in fact f is to x: (label, closeness, relations to confirm it as)."""
    kind, a = f[0], f[1]
    first = a == x  # x is a: the older side, for directional facts
    if kind == "parent":
        return ("Child", 1, ["child"]) if first else ("Parent", 0, ["parent"])
    if kind == "anc":
        n = f[3]
        word = {2: "grand", 3: "great_grand"}.get(n)
        if first:
            return _greats(n, "child"), 20 + n, [f"{word}child"] if word else []
        return _greats(n, "parent"), 10 + n, [f"{word}parent"] if word else []
    if kind == "aunt":
        return ("Niece or nephew", 31, ["niece_nephew"]) if first else ("Aunt or uncle", 30, ["aunt_uncle"])
    if kind == "pil":
        return ("Child-in-law", 41, ["child_in_law"]) if first else ("Parent-in-law", 40, ["parent_in_law"])
    return {
        "spouse": ("Spouse", 2, ["spouse"]),
        "full": ("Sibling", 3, ["sibling"]),
        "half": ("Half-sibling", 4, ["half_sibling"]),
        "sib": ("Sibling (half or full)", 5, ["sibling", "half_sibling"]),
        "cousin": ("First cousin", 32, ["cousin"]),
        "sil": ("Sibling-in-law", 42, ["sibling_in_law"]),
    }[kind]


def relatives(fam: Family, x: int) -> list[Relative]:
    """Everyone related to x, each once, by the closest relation (a stated one first)."""
    best: dict[int, tuple] = {}
    for f, via in fam.facts.items():
        if x not in (f[1], f[2]):
            continue
        other = f[2] if f[1] == x else f[1]
        label, order, confirm = _label(f, x)
        rid = fam.stated.get(f)
        rank = (rid is None, order)
        if other not in best or rank < best[other][0]:
            best[other] = (rank, Relative(other, label, order, rid, None if rid is not None else via,
                                          [] if f in fam.stated else confirm))
    return sorted((r for _, r in best.values()), key=lambda r: (r.order, r.person_id))


def conflict_text(s: Session, conflict: FamilyConflict) -> str:
    """A FamilyConflict in words, with names."""
    detail = conflict.args[0]
    if isinstance(detail, str):
        return detail
    what, people, others = detail
    name = lambda i: (s.get(Person, i).name if s.get(Person, i) else f"#{i}")  # noqa: E731
    names = lambda ids: " and ".join(map(name, ids)) if len(ids) < 3 else ", ".join(map(name, ids[:-1])) + f" and {name(ids[-1])}"  # noqa: E731
    if what == "too_many_parents":
        if len(people) == 1:
            return f"{name(people[0])} would have {len(others)} parents ({names(others)})"
        return f"{names(people)} are full siblings, so they'd have {len(others)} parents ({names(others)})"
    if what == "half_and_full":
        return f"{names(people)} are full siblings (the same two parents), not half-siblings"
    if what == "grandparent_does_not_fit":
        return f"{name(people[0])} can't be {name(people[1])}'s grandparent: both of {names(others)} already have their two parents"
    if what == "own_ancestor":
        return f"{name(people[0])} would be their own ancestor"
    if what == "parent_and_sibling":
        return f"{name(people[0])} can't be both a parent and a sibling of {name(people[1])}"
    if what == "parent_and_spouse":
        return f"{name(people[0])} can't be both a parent and the spouse of {name(people[1])}"
    return str(detail)


def add(s: Session, person_id: int, other_id: int, relation: Relation, also: Iterable = ()) -> Optional[str]:
    """State a relationship (undoable, with `also`: adding the other person, say, in the same
    batch); FamilyConflict if it can't be, ValueError if it's already stated."""
    if person_id == other_id:
        raise FamilyConflict("someone can't be related to themselves")
    kind, a, b = stated_row(person_id, other_id, relation)
    existing = s.exec(select(Relationship).where(
        ((Relationship.a_id == a) & (Relationship.b_id == b)) | ((Relationship.a_id == b) & (Relationship.b_id == a))
    )).all()
    if any((r.kind, r.a_id, r.b_id) == (kind, a, b) for r in existing):
        raise ValueError("that's already set")
    if existing:
        raise FamilyConflict(f"they're already related ({existing[0].kind.replace('_', '-')}); remove that first")
    load(s, (kind, a, b))  # raises if the family can't be like that
    row = Relationship(kind=kind, a_id=a, b_id=b)
    p, o = s.get(Person, person_id), s.get(Person, other_id)
    return editlog.record(s, [*also, (row, editlog.CREATED, True)], f"{o.name}: {relation.replace('_', '-')} of {p.name}")


def remove(s: Session, row: Relationship) -> Optional[str]:
    return editlog.record(s, [(row, editlog.DELETED, True)], f"remove a {row.kind.replace('_', '-')} relationship")


def merge_changes(s: Session, source_id: int, target_id: int) -> list:
    """Moving source's relationships to target (merging people): repointed, or dropped where target
    already has one with that person or it would relate target to itself."""
    changes = []
    rows = s.exec(select(Relationship)).all()
    pairs = {frozenset((r.a_id, r.b_id)) for r in rows if source_id not in (r.a_id, r.b_id)}
    for r in rows:
        if source_id not in (r.a_id, r.b_id):
            continue
        a = target_id if r.a_id == source_id else r.a_id
        b = target_id if r.b_id == source_id else r.b_id
        if r.kind in SYMMETRIC:
            a, b = sorted((a, b))
        if a == b or frozenset((a, b)) in pairs:
            changes.append((r, editlog.DELETED, True))
            continue
        pairs.add(frozenset((a, b)))
        changes += [(r, "a_id", a), (r, "b_id", b)]
    return changes
