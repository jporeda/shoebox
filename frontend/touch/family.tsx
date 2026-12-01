import { useState } from "react";
import { faceUrl, type Person, type Relation } from "../src/api";
import { RELATIONS, relationLabel, useFamily, usePeople } from "../src/peopleData";
import { personHref, pushScreen } from "./route";

const NEW = "new";

/** A person's family, in their Details sheet: who's who to them (set here or on the other person,
 *  and what follows from it), each a tap away; Remove for what was set, Confirm for what was worked
 *  out; and a row to add someone. */
export function FamilySection({ person, onOpen }: { person: Person; onOpen?: () => void }) {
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
  const open = (id: number) => (onOpen?.(), pushScreen(personHref(id)));
  return (
    <div className="t-family">
      <h3 className="t-h3">Family</h3>
      {fam.relatives.length > 0 ? (
        <ul className="t-family__list">
          {fam.relatives.map((r) => (
            <li key={r.person_id} className={`t-family__row ${r.relationship_id ? "" : "is-worked-out"}`}>
              <button type="button" className="t-family__who" onClick={() => open(r.person_id)} aria-label={`${r.name}, ${r.relation}. Open their page`}>
                {r.cover_face_id ? <img className="t-family__avatar" src={faceUrl(r.cover_face_id)} alt="" /> : <span className="t-family__avatar" aria-hidden />}
                <span className="t-family__text">
                  <span className="t-family__name">{r.name}</span>
                  <span className="t-family__rel">
                    {r.relation}
                    {!r.relationship_id && <span className="t-muted">{r.via_name ? ` · worked out via ${r.via_name}` : " · worked out"}</span>}
                  </span>
                </span>
              </button>
              <span className="t-family__actions">
                {r.relationship_id ? (
                  <button type="button" className="t-btn t-btn--plain" disabled={fam.busy}
                    onClick={() => fam.remove(r.relationship_id!)} aria-label={`Remove ${r.name} as ${r.relation}`}>
                    Remove
                  </button>
                ) : (
                  r.confirm.map((c) => (
                    <button key={c} type="button" className="t-btn" disabled={fam.busy}
                      onClick={() => fam.confirm(r.person_id, c as Relation)}
                      aria-label={`Confirm ${r.name} as ${relationLabel(c)}`}>
                      {r.confirm.length > 1 ? relationLabel(c).replace("Sibling", "Full").replace("Half-sibling", "Half") : "Confirm"}
                    </button>
                  ))
                )}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        !fam.loading && <p className="t-muted t-small">No family set yet.</p>
      )}
      <div className="t-family__add">
        <select aria-label="Relation" value={relation} onChange={(e) => setRelation(e.target.value as Relation | "")}>
          <option value="">Add a…</option>
          {RELATIONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
        </select>
        <select aria-label="Who" value={who} onChange={(e) => setWho(e.target.value)}>
          <option value="">Who?</option>
          {others.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          <option value={NEW}>＋ Someone new…</option>
        </select>
        {who === NEW && (
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Their name" autoCapitalize="words"
            autoCorrect="off" spellCheck={false} enterKeyHint="done" aria-label="New person's name"
            onKeyDown={(e) => e.key === "Enter" && add()} />
        )}
        <button type="button" className="t-btn t-btn--primary" disabled={!ready || fam.busy} onClick={add}>
          Add
        </button>
      </div>
      {fam.error && <p className="t-error">{fam.error}</p>}
      <p className="t-muted t-small">
        Set either way round: it shows on both people. What follows for certain (a sibling's parent, a parent's
        sibling, a grandparent's parent…) is worked out; Confirm keeps it even if what it came from changes.
      </p>
    </div>
  );
}
