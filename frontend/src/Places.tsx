import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, type PlaceKind, type PlaceName } from "./api";

const KINDS: { kind: PlaceKind; label: string; hint: string }[] = [
  { kind: "location", label: "Locations", hint: "General areas (“Cape Cod”, “Grandma’s farm”), exported as keywords." },
  { kind: "country", label: "Countries", hint: "Exported as the photo’s country." },
  { kind: "state", label: "States", hint: "Exported as the photo’s state or province." },
  { kind: "city", label: "Cities", hint: "Exported as the photo’s city, with the town centre on the map." },
];

/** Place names on photos: fix a typo or the capitals once and every photo with that name follows.
 *  Renaming onto a name that already exists merges the two. Every change can be undone. */
export function Places() {
  const names = useQuery({ queryKey: ["placeNames"], queryFn: api.placeNames });
  const [kind, setKind] = useState<PlaceKind>("location");
  const [filter, setFilter] = useState("");
  const shown = (names.data ?? []).filter((n) => n.kind === kind && n.name.toLowerCase().includes(filter.trim().toLowerCase()));
  const count = (k: PlaceKind) => (names.data ?? []).filter((n) => n.kind === k).length;
  const about = KINDS.find((k) => k.kind === kind)!;
  return (
    <div className="places pad">
      <h2>Places</h2>
      <p className="muted small">
        The place names on your photos. Fix a typo or the capitals here and every photo with that name changes. Rename one to a
        name that already exists to merge them. Each change can be undone (↶ Undo, or ⌘Z).
      </p>
      <div className="seg places__tabs" role="tablist">
        {KINDS.map((k) => (
          <button key={k.kind} role="tab" aria-selected={kind === k.kind} className={`btn ${kind === k.kind ? "btn--primary" : "btn--ghost"}`}
            onClick={() => setKind(k.kind)}>
            {k.label} <span className="places__count">{names.data ? count(k.kind) : ""}</span>
          </button>
        ))}
      </div>
      <p className="muted small">{about.hint}</p>
      <input className="places__filter" type="search" placeholder={`Find in ${about.label.toLowerCase()}…`} value={filter}
        onChange={(e) => setFilter(e.target.value)} aria-label={`Find in ${about.label.toLowerCase()}`} />
      {names.isLoading && <p className="muted">Loading…</p>}
      {names.data && shown.length === 0 && (
        <p className="muted">{filter ? "No names match." : `No ${about.label.toLowerCase()} on any photo yet.`}</p>
      )}
      {shown.length > 0 && (
        <table className="places__table">
          <thead>
            <tr>
              <th>Name</th>
              <th className="num">Photos</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {shown.map((n) => <NameRow key={n.id} n={n} />)}
          </tbody>
        </table>
      )}
    </div>
  );
}

function NameRow({ n }: { n: PlaceName }) {
  const qc = useQueryClient();
  const [text, setText] = useState(n.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [merge, setMerge] = useState<PlaceName | null>(null); // the name this would join, waiting for a yes
  useEffect(() => (setText(n.name), setMerge(null), setError("")), [n.name]);
  const changed = text.trim().split(/\s+/).join(" ") !== n.name && text.trim() !== "";
  const refresh = () => {
    for (const k of ["placeNames", "places", "locations", "photo", "edits"]) qc.invalidateQueries({ queryKey: [k] });
  };
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      setMerge(null);
      refresh();
    } catch (e) {
      const into = e instanceof ApiError && e.status === 409 ? (e.detail as { merge_into?: PlaceName })?.merge_into : undefined;
      if (into) setMerge(into);
      else setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <tr className={merge ? "is-merging" : ""}>
      <td>
        <form onSubmit={(e) => (e.preventDefault(), changed && run(() => api.renamePlaceName(n.id, text)))}>
          <input value={text} onChange={(e) => (setText(e.target.value), setMerge(null))} aria-label={`Name: ${n.name}`}
            onKeyDown={(e) => e.key === "Escape" && (setText(n.name), setMerge(null))} />
        </form>
        {merge && (
          <div className="places__merge" role="alert">
            “{merge.name}” is already a name ({merge.photos} photo{merge.photos === 1 ? "" : "s"}). Merge the {n.photos} photo
            {n.photos === 1 ? "" : "s"} with “{n.name}” into it?
            <button className="btn btn--primary" disabled={busy} onClick={() => run(() => api.renamePlaceName(n.id, text, true))}>
              Merge
            </button>
            <button className="btn btn--ghost" onClick={() => (setText(n.name), setMerge(null))}>
              Cancel
            </button>
          </div>
        )}
        {error && <span className="error">{error}</span>}
      </td>
      <td className="num">{n.photos}</td>
      <td className="places__actions">
        <button className="btn btn--primary" disabled={!changed || busy || !!merge} onClick={() => run(() => api.renamePlaceName(n.id, text))}>
          Rename
        </button>
        {n.photos === 0 && (
          <button className="btn btn--ghost" disabled={busy} onClick={() => run(() => api.deletePlaceName(n.id))}
            title="No photo has this name now (it's kept so older changes can be undone)">
            Remove
          </button>
        )}
      </td>
    </tr>
  );
}
