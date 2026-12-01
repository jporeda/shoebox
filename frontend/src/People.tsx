import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, faceName, faceUrl, pairLabel, type Cluster, type Face, type ListParams, type Person, type ReviewGroup } from "./api";
import { useLongPress, useRemembered, useSaveOnLeave, useTouch } from "./hooks";
import { gridHref, navigate, photoHref } from "./route";

import { FamilyPanel } from "./Family";
import { birthdayLabel, daysIn, monthName, usePeople, useTwins, type Pair } from "./peopleData";

export { usePeople, useTwins };
export type { Pair };

/** "Ana or Ben" buttons for a person's known twins (nothing if they have none). */
export function TwinChoices({ personId, name, onPick, prefix = "", suffix = "", className = "btn btn--ghost", disabled }: {
  personId: number | null | undefined;
  name: string;
  onPick: (pair: Pair) => void;
  prefix?: string;
  suffix?: string;
  className?: string;
  disabled?: boolean;
}) {
  const { twinsOf } = useTwins();
  return (
    <>
      {twinsOf(personId).map((t) => (
        <button key={t.id} className={className} disabled={disabled} title="One of the two, not sure which"
          onClick={() => onPick({ person_id: personId!, alt_person_id: t.id })}>
          {prefix}{pairLabel(name, t.name)}{suffix}
        </button>
      ))}
    </>
  );
}

function useInvalidateFaces() {
  const qc = useQueryClient();
  return () => {
    for (const k of ["clusters", "people", "person", "personFaces", "photoFaces", "faceStats", "faceReview", "edits", "photos"])
      qc.invalidateQueries({ queryKey: [k] });
  };
}

/** Name box with autocomplete over existing people; Enter submits. */
export function NameInput({
  onSubmit,
  onPair,
  placeholder = "Who is this?",
  autoFocus,
  busy,
}: {
  onSubmit: (name: string) => void;
  /** Set where faces are being named: known twins are then offered as "Ana or Ben" too. */
  onPair?: (pair: Pair) => void;
  placeholder?: string;
  autoFocus?: boolean;
  busy?: boolean;
}) {
  const people = usePeople();
  const { pairs } = useTwins();
  const touch = useTouch();
  const [name, setName] = useState("");
  // A name that matches no one creates a new person on submit; say so, so a typo doesn't quietly
  // make a duplicate. Only once the people list has loaded, to avoid a false "new" while loading.
  const typed = name.trim();
  const said = typed.toLowerCase();
  const pair = onPair
    ? pairs.find((p) => p.label.toLowerCase() === said || p.label.toLowerCase().split(" or ").reverse().join(" or ") === said)
    : undefined;
  const isNew =
    typed !== "" && !pair && !!people.data && !people.data.some((p) => p.name.trim().toLowerCase() === typed.toLowerCase());
  return (
    <form
      className={`field__inline ${isNew ? "name-input--new" : ""}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (pair && onPair) {
          onPair(pair.pair);
          setName("");
        } else if (name.trim()) {
          onSubmit(name.trim());
          setName("");
        }
      }}
    >
      <input
        list={onPair ? "people-names-pairs" : "people-names"}
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder={placeholder}
        autoFocus={autoFocus}
        // Names, not words: no autocorrect or spelling fixes that would turn "Siobhan" into someone new.
        autoCorrect="off"
        spellCheck={false}
        autoCapitalize="words"
        // Turn off the keyboard's own suggestions on touch. Not on desktop: Firefox also hides the
        // datalist (the list of existing people) when autocomplete is off.
        autoComplete={touch ? "off" : undefined}
      />
      <datalist id="people-names">
        {people.data?.map((p) => <option key={p.id} value={p.name} />)}
      </datalist>
      {onPair && (
        <datalist id="people-names-pairs">
          {people.data?.map((p) => <option key={p.id} value={p.name} />)}
          {pairs.map((p) => <option key={p.label} value={p.label} />)}
        </datalist>
      )}
      <button className="btn btn--primary" type="submit" disabled={busy || !name.trim()}>
        Name
      </button>
      {isNew && (
        <span className="field__hint name-input__hint" aria-live="polite">
          New person: {typed}
        </span>
      )}
    </form>
  );
}

export function FaceThumb({
  face,
  selected,
  dimmed,
  onClick,
  caption,
  photoList = {},
}: {
  face: Face;
  selected?: boolean;
  dimmed?: boolean;
  onClick?: (e: React.MouseEvent) => void;
  caption?: string;
  /** The list Prev/Next walk through when a double-click opens the face's photo. */
  photoList?: ListParams;
}) {
  const who = faceName(face) ?? ""; // no "age ≈N": the face-age model is unreliable on old scans
  const open = () => navigate(photoHref(face.photo_id, photoList));
  // Finger: tap toggles as with a mouse click; press and hold opens the photo (mouse: double-click).
  const press = useLongPress(open);
  return (
    <button
      className={`face ${selected ? "is-selected" : ""} ${dimmed ? "is-dimmed" : ""}`}
      {...press.handlers}
      onClick={(e) => {
        if (press.consumeLongPress()) return;
        onClick?.(e);
      }}
      onDoubleClick={open}
      title={`${who ? `${who} · ` : ""}double-click to open the photo`}
    >
      <img src={faceUrl(face.id)} alt="" loading="lazy" />
      {caption !== undefined && <span className="face__cap">{caption}</span>}
    </button>
  );
}

// Scroll position of each People tab, so coming back from a photo ("View 9 photos") lands where you were.
const peopleScroll = new Map<string, number>();

export function PeoplePage({ tab }: { tab: "name" | "check" | "people" }) {
  const stats = useQuery({ queryKey: ["faceStats"], queryFn: api.faceStats });
  const s = stats.data;
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (box.current) box.current.scrollTop = peopleScroll.get(tab) ?? 0;
  }, [tab]);
  return (
    <div className="people pad" ref={box} onScroll={(e) => peopleScroll.set(tab, e.currentTarget.scrollTop)}>
      <div className="people__head">
        <div className="segmented segmented--inline">
          <button className={tab === "name" ? "is-active" : ""} onClick={() => navigate("#/people")}>
            To name {s ? `(${s.unnamed_in_clusters + s.unnamed_single})` : ""}
          </button>
          <button className={tab === "check" ? "is-active" : ""} onClick={() => navigate("#/people?tab=check")}>
            Check {s ? `(${s.to_review})` : ""}
          </button>
          <button className={tab === "people" ? "is-active" : ""} onClick={() => navigate("#/people?tab=people")}>
            People {s ? `(${s.people})` : ""}
          </button>
        </div>
        {s && (
          <span className="muted">
            {s.faces} faces found · {s.named} named · {s.ignored} ignored
          </span>
        )}
      </div>
      {tab === "name" ? <ToName /> : tab === "check" ? <Check /> : <PeopleList />}
    </div>
  );
}

function ToName() {
  const touch = useTouch();
  const clusters = useQuery({ queryKey: ["clusters", false], queryFn: () => api.clusters(false) });
  const [showSingles, setShowSingles] = useState(false);
  if (clusters.isLoading) return <p className="muted">Loading…</p>;
  return (
    <div className="clusters">
      <p className="muted small">
        Faces that look alike are grouped. {touch ? "Tap" : "Click"} faces to leave them out, then type a name (or pick a
        suggestion). Children often split into several groups by age; give each the same name.{" "}
        {touch ? "Press and hold a face to open its photo. Undo is at the top right." : "Undo with ⌘Z."}
      </p>
      {clusters.data?.length === 0 && <p className="empty">No unnamed groups left.</p>}
      {clusters.data?.map((c) => <ClusterCard key={c.cluster_id} cluster={c} />)}
      <button className="btn btn--ghost" onClick={() => setShowSingles((v) => !v)}>
        {showSingles ? "Hide" : "Show"} faces that didn't group with anyone
      </button>
      {showSingles && <Singles />}
    </div>
  );
}

function Check() {
  const touch = useTouch();
  const review = useQuery({ queryKey: ["faceReview"], queryFn: api.faceReview });
  if (review.isLoading) return <p className="muted">Loading…</p>;
  return (
    <div className="clusters">
      <p className="muted small">
        Faces the app thinks it recognizes, by person and 5-year bracket (their age, where you've set a birth year;
        otherwise the photos' years), most confident first. <b>?</b> marks names it applied itself;{" "}
        <i>maybe</i> marks suggestions it wasn't sure enough to apply (and every young child: under 6 by their birth year).{" "}
        {touch ? "Tap" : "Click"} the wrong ones, then Confirm: the rest become confirmed and teach the matcher; the{" "}
        {touch ? "tapped" : "clicked"} ones are remembered as “not them”.
      </p>
      {review.data?.length === 0 && <p className="empty">Nothing to check. Name more faces, or run “Infer dates & names”.</p>}
      {review.data?.map((g) => <CheckGroup key={`${g.person_id}:${g.age_lo ?? "-"}:${g.year_lo ?? "-"}`} group={g} />)}
    </div>
  );
}

/** "age 5–9" (from the birth year), "photos 1980–84" (no birth year) or "undated": the group's bracket. */
function ageLabel(group: ReviewGroup): string {
  if (group.age_lo != null) return `age ${group.age_lo}–${group.age_lo + 4}`;
  if (group.year_lo != null) return `photos ${group.year_lo}–${String(group.year_lo + 4).slice(-2)}`;
  return "undated";
}

/** Opens the photo page on these faces' photos; Prev / Next then step through just those photos,
 *  where each face can be checked with the rest of the photo in view (Accept all guesses, Yes/No). */
function ViewPhotos({ faces }: { faces: Face[] }) {
  const ids = [...new Set(faces.map((f) => f.photo_id))];
  if (!ids.length) return null;
  return (
    <a className="btn btn--ghost" href={photoHref(ids[0], { ids: ids.join(",") })} title="Step through these photos on the photo page">
      View {ids.length === 1 ? "photo" : `${ids.length} photos`}
    </a>
  );
}

function CheckGroup({ group }: { group: ReviewGroup }) {
  const invalidate = useInvalidateFaces();
  const qc = useQueryClient();
  // Kept when "View photos" (or anything else) leaves the page: coming back must not lose the marks,
  // or Confirm would confirm the faces you said were wrong.
  const [wrong, setWrong] = useRemembered(`check:${group.person_id}:${group.age_lo ?? "-"}:${group.year_lo ?? "-"}`, new Set<number>());
  const run = useMutation({
    // pair: confirm the right-looking ones as "this person or their twin" instead of as them.
    mutationFn: async (pair?: Pair) => {
      const bad = group.faces.filter((f) => wrong.has(f.id)).map((f) => f.id);
      const good = group.faces.filter((f) => !wrong.has(f.id)).map((f) => f.id);
      if (bad.length) await api.rejectFaces(bad);
      if (good.length) await (pair ? api.assignFaces(good, pair) : api.acceptFaces(good));
    },
    onSuccess: () => {
      setWrong(new Set());
      invalidate();
      qc.invalidateQueries({ queryKey: ["faceReview"] });
      // Confirming queues "Infer dates & names", which re-matches the other faces; looking at the
      // jobs now lets App's job watcher refresh this page again when that run finishes.
      qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
  return (
    <section className="cluster">
      <div className="cluster__actions">
        <a className="person-link" href={`#/people/${group.person_id}`}>
          {group.name}
        </a>
        <span className="cluster__age">{ageLabel(group)}</span>
        <span className="muted small">
          {group.faces.filter((f) => !wrong.has(f.id)).length} of {group.faces.length} look right
          {group.person_total > group.faces.length && ` · ${group.person_total} to check in all`}
        </span>
        <button className="btn btn--primary" onClick={() => run.mutate(undefined)} disabled={run.isPending}>
          Confirm
        </button>
        <TwinChoices personId={group.person_id} name={group.name} prefix="Confirm as " onPick={(p) => run.mutate(p)} disabled={run.isPending} />
        <ViewPhotos faces={group.faces} />
      </div>
      <div className="cluster__faces">
        {group.faces.map((f) => (
          <FaceThumb
            key={f.id}
            face={f}
            dimmed={wrong.has(f.id)}
            caption={`${f.source === "auto" && f.person_id ? "?" : "maybe"}${f.suggested_name && f.suggested_alt_name ? ` ${pairLabel(f.suggested_name, f.suggested_alt_name)}?` : ""} ${Math.round((f.confidence ?? 0) * 100)}% ${f.year_label}`}
            onClick={() =>
              setWrong((prev) => {
                const next = new Set(prev);
                next.has(f.id) ? next.delete(f.id) : next.add(f.id);
                return next;
              })
            }
          />
        ))}
      </div>
    </section>
  );
}

function ClusterCard({ cluster }: { cluster: Cluster }) {
  const invalidate = useInvalidateFaces();
  const [excluded, setExcluded] = useState<Set<number>>(new Set());
  const [all, setAll] = useState<Face[] | null>(null);
  const [error, setError] = useState("");
  const faces = all ?? cluster.faces;
  // Hidden members of a big group go with the name. Use the ids listed with this group,
  // not a fresh fetch by cluster id: regrouping renumbers clusters.
  const loadAll = async () => {
    const members = new Set(cluster.member_ids);
    setAll((await api.clusterFaces(cluster.cluster_id)).filter((f) => members.has(f.id)));
  };

  const run = useMutation({
    mutationFn: async (action: { name?: string; person_id?: number; alt_person_id?: number; ignore?: boolean }) => {
      const ids = cluster.member_ids.filter((id) => !excluded.has(id));
      if (action.ignore) return api.ignoreFaces(ids);
      return api.assignFaces(ids, action.person_id ? { person_id: action.person_id, alt_person_id: action.alt_person_id } : { name: action.name });
    },
    onSuccess: invalidate,
    onError: (e) => setError(e instanceof ApiError ? e.message : String(e)),
  });

  const toggle = (id: number) =>
    setExcluded((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  return (
    <section className="cluster">
      <div className="cluster__faces">
        {faces.map((f) => (
          <FaceThumb key={f.id} face={f} dimmed={excluded.has(f.id)} onClick={() => toggle(f.id)} caption={f.year_label || undefined} />
        ))}
        {!all && cluster.size > cluster.faces.length && (
          <button className="btn btn--ghost" onClick={loadAll}>
            +{cluster.size - cluster.faces.length} more
          </button>
        )}
      </div>
      <div className="cluster__actions">
        <span className="muted small">
          {cluster.size - excluded.size} of {cluster.size} faces
        </span>
        {cluster.suggestion && (
          <button className="chip" onClick={() => run.mutate({ person_id: cluster.suggestion!.person_id })} disabled={run.isPending}>
            {cluster.suggestion.name}? <span className="muted">{Math.round(cluster.suggestion.similarity * 100)}%</span>
          </button>
        )}
        {cluster.suggestion && (
          <TwinChoices personId={cluster.suggestion.person_id} name={cluster.suggestion.name} suffix="?" className="chip"
            onPick={(p) => run.mutate(p)} disabled={run.isPending} />
        )}
        <NameInput onSubmit={(name) => run.mutate({ name })} onPair={(p) => run.mutate(p)} busy={run.isPending} />
        <button className="btn btn--ghost" onClick={() => run.mutate({ ignore: true })} disabled={run.isPending} title="Strangers, background people, not faces">
          Ignore
        </button>
        {error && <span className="error">{error}</span>}
      </div>
    </section>
  );
}

function Singles() {
  const singles = useQuery({ queryKey: ["clusters", true], queryFn: () => api.clusters(true) });
  const invalidate = useInvalidateFaces();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const faces = singles.data?.[0]?.faces ?? [];
  const act = async (fn: () => Promise<unknown>) => {
    await fn();
    setSelected(new Set());
    invalidate();
  };
  return (
    <section className="cluster">
      <div className="cluster__faces">
        {faces.map((f) => (
          <FaceThumb
            key={f.id}
            face={f}
            selected={selected.has(f.id)}
            onClick={() =>
              setSelected((prev) => {
                const next = new Set(prev);
                next.has(f.id) ? next.delete(f.id) : next.add(f.id);
                return next;
              })
            }
            caption={f.year_label || undefined}
          />
        ))}
        {faces.length === 0 && <span className="muted">None.</span>}
      </div>
      {selected.size > 0 && (
        <div className="cluster__actions">
          <span className="muted small">{selected.size} selected</span>
          <NameInput onSubmit={(name) => act(() => api.assignFaces([...selected], { name }))} onPair={(p) => act(() => api.assignFaces([...selected], p))} />
          <button className="btn btn--ghost" onClick={() => act(() => api.ignoreFaces([...selected]))}>
            Ignore
          </button>
        </div>
      )}
    </section>
  );
}

function PeopleList() {
  const people = usePeople();
  if (people.isLoading) return <p className="muted">Loading…</p>;
  if (!people.data?.length) return <p className="empty">Nobody named yet. Start in “To name”.</p>;
  return (
    <div className="person-grid">
      {people.data.map((p) => (
        <a key={p.id} className="person-card" href={`#/people/${p.id}`}>
          {p.cover_face_id ? <img src={faceUrl(p.cover_face_id)} alt="" /> : <span className="person-card__blank" />}
          <span className="person-card__name">
            {p.name}
            {p.kind === "pet" && <span className="badge person-card__pet">pet</span>}
          </span>
          <span className="muted small">
            {p.photo_count} photo{p.photo_count === 1 ? "" : "s"}{p.auto_count > 0 && ` (${p.auto_count} to check)`}
            {p.first_year && ` · ${p.first_year}${p.last_year !== p.first_year ? `–${p.last_year}` : ""}`}
            {p.maiden_name && ` · née ${p.maiden_name}`}
            {birthdayLabel(p) && ` · b. ${birthdayLabel(p)}`}
          </span>
        </a>
      ))}
    </div>
  );
}

export function PersonPage({ id }: { id: number }) {
  const qc = useQueryClient();
  const invalidate = useInvalidateFaces();
  const people = usePeople();
  const person = people.data?.find((p) => p.id === id);
  const faces = useQuery({ queryKey: ["personFaces", id], queryFn: () => api.personFaces(id) });
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [error, setError] = useState("");
  const touch = useTouch();
  useEffect(() => setSelected(new Set()), [id]);

  const save = async (body: Parameters<typeof api.updatePerson>[1]) => {
    setError("");
    try {
      await api.updatePerson(id, body);
      qc.invalidateQueries({ queryKey: ["people"] });
      qc.invalidateQueries({ queryKey: ["edits"] });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const act = async (fn: () => Promise<unknown>) => {
    await fn();
    setSelected(new Set());
    invalidate();
  };

  // Saved on Enter, on clicking away, and when you leave the page with the change still typed.
  const nameField = useSaveOnLeave((value) => {
    const v = value.trim();
    if (person && v && v !== person.name) save({ name: v });
  }, id);
  const maidenField = useSaveOnLeave((value) => {
    const v = value.trim() || null;
    if (person && v !== (person.maiden_name ?? null)) save({ maiden_name: v });
  }, id);
  const yearField = useSaveOnLeave((value) => {
    const v = value.trim() ? Number(value) : null;
    if (person && v !== person.birth_year && (v === null || Number.isInteger(v))) save({ birth_year: v });
  }, id);

  if (!person) return <div className="pad muted">{people.isLoading ? "Loading…" : "Person not found."}</div>;
  return (
    <div className="people pad">
      <a className="btn btn--ghost" href="#/people?tab=people">
        ← People
      </a>
      <div className="person-head">
        <input
          className="person-head__name"
          aria-label="Name"
          title="Click to rename"
          key={person.name}
          defaultValue={person.name}
          {...nameField}
        />
        <div className="field">
          <span className="field__label">Person or pet</span>
          <div className="segmented segmented--inline" role="group" aria-label="Person or pet">
            {(["person", "pet"] as const).map((k) => (
              <button
                key={k}
                className={person.kind === k ? "is-active" : ""}
                aria-pressed={person.kind === k}
                onClick={() => person.kind !== k && save({ kind: k })}
              >
                {k === "person" ? "Person" : "Pet"}
              </button>
            ))}
          </div>
        </div>
        <label className="field">
          <span className="field__label">
            {person.kind === "pet" ? "Birth year (not used for dating pets)" : "Birth year (dates photos from their age)"}
          </span>
          <input
            key={String(person.birth_year)}
            type="number"
            defaultValue={person.birth_year ?? ""}
            placeholder="e.g. 1972"
            {...yearField}
          />
        </label>
        <div className="field">
          <span className="field__label">Birthday</span>
          <div className="field__inline">
            <select aria-label="Birth month" value={person.birth_month ?? ""}
              onChange={(e) => {
                const m = e.target.value ? Number(e.target.value) : null;
                // A day past the new month's end (Jan 31 → Feb) drops to its last day.
                const d = m && person.birth_day ? Math.min(person.birth_day, daysIn(m, person.birth_year)) : null;
                save({ birth_month: m, birth_day: d });
              }}>
              <option value="">Month</option>
              {Array.from({ length: 12 }, (_, i) => <option key={i} value={i + 1}>{monthName(i + 1)}</option>)}
            </select>
            <select aria-label="Birth day" value={person.birth_day ?? ""} disabled={!person.birth_month}
              onChange={(e) => save({ birth_day: e.target.value ? Number(e.target.value) : null })}>
              <option value="">Day</option>
              {person.birth_month && Array.from({ length: daysIn(person.birth_month, person.birth_year) }, (_, i) => <option key={i} value={i + 1}>{i + 1}</option>)}
            </select>
          </div>
        </div>
        {person.kind !== "pet" && (
          <label className="field">
            <span className="field__label">Maiden name (last name at birth)</span>
            <input key={person.maiden_name ?? ""} defaultValue={person.maiden_name ?? ""} placeholder="e.g. Jones" {...maidenField} />
          </label>
        )}
        <label className="field">
          <span className="field__label">Same person as…</span>
          <select
            value=""
            onChange={async (e) => {
              const into = Number(e.target.value);
              const target = people.data?.find((p) => p.id === into);
              if (target && window.confirm(`Move all of ${person.name}'s faces to ${target.name}?`)) {
                await api.mergePerson(id, into);
                invalidate();
                navigate(`#/people/${into}`);
              }
            }}
          >
            <option value="">Merge into…</option>
            {people.data?.filter((p) => p.id !== id).map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <a className="btn btn--ghost" href={gridHref({ person_id: id, order: "chrono" })}>
          Show {person.photo_count} photo{person.photo_count === 1 ? "" : "s"} →
        </a>
        {error && <span className="error">{error}</span>}
      </div>
      <FamilyPanel person={person} />
      {(person.double_photo_ids ?? []).length > 0 && (
        // Why there are more faces here than photos: the same person on two faces of one photo.
        <p className="person-note small">
          {person.name} is named on more than one face in {(person.double_photo_ids ?? []).length} photo
          {(person.double_photo_ids ?? []).length === 1 ? "" : "s"}, so there are more faces here than photos. Usually one of
          them is someone else.{" "}
          <a href={photoHref((person.double_photo_ids ?? [])[0], { ids: (person.double_photo_ids ?? []).join(",") })}>
            Check {(person.double_photo_ids ?? []).length === 1 ? "it" : "them"} →
          </a>
        </p>
      )}
      <p className="muted small">
        Oldest to newest. A face that doesn't belong stands out here; select it and remove it.{" "}
        {touch ? "Press and hold a face to open its photo." : "Double-click opens the photo."}
      </p>
      <div className="strip">
        {faces.data?.map((f) => (
          <FaceThumb
            key={f.id}
            face={f}
            selected={selected.has(f.id)}
            caption={`${f.source === "auto" ? "? " : ""}${orOther(f, id)}${f.year_label || "undated"}`}
            photoList={{ person_id: id, order: "chrono" }}
            onClick={() =>
              setSelected((prev) => {
                const next = new Set(prev);
                next.has(f.id) ? next.delete(f.id) : next.add(f.id);
                return next;
              })
            }
          />
        ))}
      </div>
      {selected.size > 0 && (
        <div className="bulkbar bulkbar--static">
          <span className="muted small">{selected.size} selected</span>
          <button className="btn btn--ghost" onClick={() => act(() => api.acceptFaces([...selected]))}>
            Confirm
          </button>
          <button className="btn btn--ghost" onClick={() => act(() => api.rejectFaces([...selected], id))}>
            Not {person.name}
          </button>
          <NameInput placeholder="Move to…" onSubmit={(name) => act(() => api.assignFaces([...selected], { name }))} onPair={(p) => act(() => api.assignFaces([...selected], p))} />
          <button className="btn btn--ghost" onClick={() => act(() => api.ignoreFaces([...selected]))}>
            Ignore
          </button>
        </div>
      )}
    </div>
  );
}

/** "or Ben · " on Ana's page for a face that's one of the two (twins); "" otherwise. */
function orOther(f: Face, personId: number): string {
  if (!f.alt_person_id) return "";
  return `or ${f.person_id === personId ? f.alt_name : f.person_name} · `;
}

export type { Person };
