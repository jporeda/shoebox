import { useState } from "react";
import { faceUrl, type Person, type Relation } from "./api";
import { RELATIONS, relationLabel, useFamily, usePeople } from "./peopleData";

const NEW = "new";

/** A person's family on their page: who's who to them (set on either person, and what follows from
 *  it), Remove for what was set, Confirm for what was worked out, and a row to add someone. */
export function FamilyPanel({ person }: { person: Person }) {
  const fam = useFamily(person.id);
  const people = usePeople();
  const [relation, setRelation] = useState<Relation | "">("");
  const [who, setWho] = useState("");
  const [name, setName] = useState("");
  const others = (people.data ?? []).filter((p) => p.id !== person.id).sort((a, b) => a.name.localeCompare(b.name));
  const ready = relation && (who === NEW ? name.trim() : who);
  const add = async () => {
    if (!relation || !ready) return;
    const ok = await fam.add(relation, who === NEW ? { name: name.trim() } : { other_id: Number(who) });
    if (ok) (setWho(""), setName(""), setRelation(""));
  };
  return (
    <section className="family">
      <h3>Family</h3>
      {fam.relatives.length > 0 ? (
        <ul className="family__list">
          {fam.relatives.map((r) => (
            <li key={r.person_id} className={`family__row ${r.relationship_id ? "" : "is-worked-out"}`}>
              <a className="family__who" href={`#/people/${r.person_id}`}>
                {r.cover_face_id ? <img src={faceUrl(r.cover_face_id)} alt="" /> : <span className="family__blank" />}
                <span>
                  <strong>{r.name}</strong>
                  <span className="family__rel">
                    {r.relation}
                    {!r.relationship_id && <span className="muted">{r.via_name ? ` · worked out via ${r.via_name}` : " · worked out"}</span>}
                  </span>
                </span>
              </a>
              {r.relationship_id ? (
                <button className="btn btn--ghost" disabled={fam.busy} onClick={() => fam.remove(r.relationship_id!)}>
                  Remove
                </button>
              ) : (
                r.confirm.map((c) => (
                  <button key={c} className="btn btn--ghost" disabled={fam.busy} onClick={() => fam.confirm(r.person_id, c as Relation)}
                    title={`Set ${r.name} as ${relationLabel(c)}, so it stays whatever happens to what it was worked out from`}>
                    {r.confirm.length > 1 ? `Confirm ${relationLabel(c).toLowerCase()}` : "Confirm"}
                  </button>
                ))
              )}
            </li>
          ))}
        </ul>
      ) : (
        !fam.loading && <p className="muted small">No family set yet.</p>
      )}
      <form className="family__add" onSubmit={(e) => (e.preventDefault(), add())}>
        <select aria-label="Relation" value={relation} onChange={(e) => setRelation(e.target.value as Relation | "")}>
          <option value="">Add a…</option>
          {RELATIONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
        </select>
        <select aria-label="Who" value={who} onChange={(e) => setWho(e.target.value)}>
          <option value="">Who?</option>
          {others.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          <option value={NEW}>＋ Someone new…</option>
        </select>
        {who === NEW && <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Their name" aria-label="New person's name" />}
        <button className="btn btn--primary" disabled={!ready || fam.busy}>Add</button>
      </form>
      {fam.error && <p className="error">{fam.error}</p>}
      <p className="muted small">
        Set it on either person: it shows on both. What follows for certain (a sibling's parent, a parent's sibling, a
        grandparent's parent…) is worked out; Confirm keeps it even if what it came from changes.
      </p>
    </section>
  );
}
