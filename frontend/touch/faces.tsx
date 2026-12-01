import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, faceName, faceUrl, pairLabel, type Face } from "../src/api";
import { useRemembered } from "../src/hooks";
import { usePeople, useTwins, type Pair } from "../src/peopleData";
import { FaceZoom } from "../src/FaceZoom";
import { FACE_ZOOM, useSwitch } from "./settings";
import { primeKeyboard, type NameMode } from "./naming";

/** The "Enable zoom" switch on a photo's Advanced tab. */
export const useFaceZoomSetting = () => useSwitch(FACE_ZOOM);

/** The photo a face is on, for zooming in on the face: its preview and width / height as shown. */
export type ZoomPhoto = { src: string; aspect: number };

/** Refetch everything a face change can touch (both apps keep these query keys). */
export function useRefreshFaces() {
  const qc = useQueryClient();
  return () => {
    for (const k of ["clusters", "people", "twinPairs", "person", "personFaces", "photoFaces", "faceStats", "faceReview", "edits", "photos", "photo"])
      qc.invalidateQueries({ queryKey: [k] });
  };
}

/** Run a face action, then refresh; errors come back as text. */
export function useFaceAction() {
  const refresh = useRefreshFaces();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return { run, busy, error };
}

/** How sure the app is, in words a first-time visitor reads at a glance (no percentages). */
export const sureness = (confidence: number | null | undefined) =>
  (confidence ?? 0) >= 0.8 ? "Probably" : (confidence ?? 0) >= 0.65 ? "Maybe" : "Not sure";

/** The guess as a question: "Probably Sam?", "Maybe Sam?", "Could this be Sam?". */
export const guessQuestion = (name: string, confidence: number | null | undefined) =>
  (confidence ?? 0) >= 0.65 ? `${sureness(confidence)} ${name}?` : `Could this be ${name}?`;

/** The app's guess for a face: its own automatic name, a suggestion, or "Ana or Ben?". */
/** What's known about a face, which sets its colour on the photo and in the list: green "named" (a
 *  person confirmed it), yellow "guess" (the app has one), red "unknown". */
export function faceStatus(f: Face): "named" | "guess" | "unknown" {
  if (guessOf(f)) return "guess";
  return f.person_id && f.source !== "auto" ? "named" : "unknown";
}

export function guessOf(f: Face): { name: string; personId: number; pair: boolean } | null {
  if (f.source === "auto" && f.person_name && f.person_id) return { name: f.person_name, personId: f.person_id, pair: false };
  if (f.suggested_name && f.suggested_person_id)
    return f.suggested_alt_name
      ? { name: pairLabel(f.suggested_name, f.suggested_alt_name), personId: f.suggested_person_id, pair: true }
      : { name: f.suggested_name, personId: f.suggested_person_id, pair: false };
  return null;
}

/** A name box with the people (and known twin pairs) as suggestions. Enter or "Name" submits. */
export function NameField({ placeholder = "Who is this?", busy, onName, onPair, autoFocus, rememberAs }: {
  placeholder?: string;
  busy?: boolean;
  onName: (name: string) => void;
  onPair?: (pair: Pair) => void;
  autoFocus?: boolean;
  /** Keep a half-typed name under this key when the field goes away (another tab) and comes back. */
  rememberAs?: string;
}) {
  const people = usePeople();
  const { pairs } = useTwins();
  const [text, setText] = useRemembered(rememberAs ?? null, "");
  const typed = text.trim();
  const said = typed.toLowerCase();
  const pair = onPair ? pairs.find((p) => p.label.toLowerCase() === said || p.label.toLowerCase().split(" or ").reverse().join(" or ") === said) : undefined;
  const isNew = typed !== "" && !pair && !!people.data && !people.data.some((p) => p.name.toLowerCase() === said);
  const list = onPair ? "t-names-pairs" : "t-names";
  return (
    <form
      className="t-namefield"
      onSubmit={(e) => {
        e.preventDefault();
        if (!typed) return;
        if (pair && onPair) onPair(pair.pair);
        else onName(typed);
        setText("");
      }}
    >
      <input
        list={list}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={placeholder}
        autoFocus={autoFocus}
        autoCorrect="off"
        autoComplete="off"
        spellCheck={false}
        autoCapitalize="words"
        enterKeyHint="done"
      />
      <datalist id={list}>
        {people.data?.map((p) => <option key={p.id} value={p.name} />)}
        {onPair && pairs.map((p) => <option key={p.label} value={p.label} />)}
      </datalist>
      <button className="t-btn t-btn--primary" disabled={busy || !typed}>
        Name
      </button>
      {isNew && <span className="t-namefield__hint">New person: {typed}</span>}
    </form>
  );
}

/** Every face in one photo, each with what you can do about it. `active` is highlighted on the photo. */
export function FacesPanel({ faces, numbers, active, onActive, drawn, drawing, onDraw, photo, onNameSheet }: {
  faces: Face[];
  /** On a phone: a name box is a button that opens the naming sheet (naming.tsx) for that face. */
  onNameSheet?: (faceId: number, mode: NameMode) => void;
  /** Each face's number, shown on its card and on its box on the photo. */
  numbers?: Map<number, number>;
  /** With "Enable zoom" on (Advanced tab), each naming box can zoom in on its face in this photo. */
  photo?: ZoomPhoto;
  active: number | null;
  onActive: (id: number | null) => void;
  /** A face just drawn: its row comes into view with the name box ready. */
  drawn?: number | null;
  drawing?: boolean;
  /** Start drawing a box around a face that wasn't found. */
  onDraw?: () => void;
}) {
  const [showIgnored, setShowIgnored] = useState(false);
  const [zoomOn] = useFaceZoomSetting();
  const visible = faces.filter((f) => showIgnored || !f.ignored);
  const ignored = faces.filter((f) => f.ignored).length;
  return (
    <div className="t-faces">
      {visible.length === 0 && <p className="t-muted">No faces found in this photo.</p>}
      {visible.map((f) => (
        <FaceRow key={f.id} face={f} n={numbers?.get(f.id)} active={f.id === active} justDrawn={f.id === drawn} onActive={() => onActive(f.id === active ? null : f.id)}
          zoomPhoto={zoomOn ? photo : undefined} onNameSheet={onNameSheet} />
      ))}
      {onDraw && (
        <button className="t-btn t-btn--block" disabled={drawing} onClick={onDraw}>
          {drawing ? "Drawing: box each missed face, then tap off the photo" : "＋ Draw a face that wasn't found"}
        </button>
      )}
      {ignored > 0 && (
        <p className="t-muted t-small">
          <button className="t-link" onClick={() => setShowIgnored((s) => !s)}>
            {showIgnored ? "Hide" : "Show"} {ignored} ignored
          </button>
        </p>
      )}
    </div>
  );
}

function FaceRow({ face: f, n, active, justDrawn, onActive, zoomPhoto, onNameSheet }: {
  face: Face;
  n?: number;
  active: boolean;
  justDrawn?: boolean;
  onActive: () => void;
  zoomPhoto?: ZoomPhoto;
  onNameSheet?: (faceId: number, mode: NameMode) => void;
}) {
  const { run, busy, error } = useFaceAction();
  /** On a phone, what looks like a name box opens the naming sheet, keyboard up in the same tap. */
  const sheetField = (label: string, mode: NameMode) => (
    <button type="button" className="t-fieldbtn" disabled={busy} onClick={() => (primeKeyboard(), onNameSheet!(f.id, mode))}>
      {label}
    </button>
  );
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (justDrawn) row.current?.scrollIntoView({ block: "nearest" });
  }, [justDrawn]);
  // Picked on the photo (a tap on its box): its card comes into view, wherever it is in the list.
  useEffect(() => {
    if (active) row.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [active]);
  const num = n !== undefined && <span className={`t-face-num t-face-num--${faceStatus(f)} t-face__num`} aria-hidden>{n}</span>;
  const { twinsOf } = useTwins();
  const [renaming, setRenaming] = useState(false);
  const [orOpen, setOrOpen] = useState(false); // "one of two people, not sure which" (twins)
  const guess = guessOf(f);
  const named = f.person_name && f.source !== "auto";
  const assign = (who: Parameters<typeof api.assignFaces>[1]) => run(() => api.assignFaces([f.id], who)).then(() => setRenaming(false));
  // A face a person confirmed as one person (a twin too, once someone said which): settled, so it
  // takes one short line. "Change" opens the rest (Not …, "Ana or Ben", Rename, Or…, Ignore). A face
  // that's "Ana or Ben", not known which, keeps the full card with its "It's Ana" / "It's Ben".
  const [open, setOpen] = useState(false);
  const settled = !!named && !f.ignored && !f.alt_person_id;
  if (settled && !open && !renaming)
    return (
      <div ref={row} className={`t-face t-face--compact t-face--${faceStatus(f)} ${active ? "is-active" : ""}`}>
        <button className="t-face__crop" onClick={onActive} aria-label={`Show ${f.person_name} on the photo${n ? ` (face ${n})` : ""}`}>
          <img src={faceUrl(f.id)} alt="" loading="lazy" />
          {num}
        </button>
        <span className="t-face__name">{faceName(f)}</span>
        <button className="t-btn t-face__change" onClick={() => setOpen(true)} aria-expanded={false} aria-label={`Change ${f.person_name}`}>
          Change
        </button>
      </div>
    );
  return (
    <div ref={row} className={`t-face ${f.ignored ? "is-ignored" : `t-face--${faceStatus(f)}`} ${active ? "is-active" : ""}`}>
      <button className="t-face__crop" onClick={onActive} aria-label={`Show on the photo${n ? ` (face ${n})` : ""}`}>
        <img src={faceUrl(f.id)} alt="" loading="lazy" />
        {num}
      </button>
      <div className="t-face__body">
        {f.ignored ? (
          <>
            <span className="t-muted">Ignored</span>
            <button className="t-btn" disabled={busy} onClick={() => run(() => api.ignoreFaces([f.id], false))}>
              Un-ignore
            </button>
          </>
        ) : guess ? (
          <>
            <span className="t-face__q">{guessQuestion(guess.name, f.confidence)}</span>
            <div className="t-face__actions">
              {/* Two equal answers (neither looks already chosen): the pumpkin fill is for "do this". */}
              <button className="t-btn t-btn--answer" disabled={busy} onClick={() => run(() => api.acceptFaces([f.id]))}>
                ✓ Yes
              </button>
              <button className="t-btn t-btn--answer" disabled={busy} onClick={() => run(() => api.rejectFaces([f.id]))}>
                ✕ No
              </button>
              {!guess.pair &&
                twinsOf(guess.personId).map((t) => (
                  <button key={t.id} className="t-btn" disabled={busy} onClick={() => assign({ person_id: guess.personId, alt_person_id: t.id })}>
                    {pairLabel(guess.name, t.name)}
                  </button>
                ))}
            </div>
            {onNameSheet ? sheetField("Or someone else…", { kind: "name" })
              : <NameField placeholder="Or someone else…" busy={busy} onName={(name) => assign({ name })} onPair={assign}
                  rememberAs={`t-face-or:${f.id}`} />}
          </>
        ) : named && !renaming ? (
          <>
            <span className="t-face__name">{faceName(f)}</span>
            <div className="t-face__actions">
              {f.alt_person_id && f.person_id ? (
                <>
                  <button className="t-btn" disabled={busy} onClick={() => assign({ person_id: f.person_id! })}>
                    It's {f.person_name}
                  </button>
                  <button className="t-btn" disabled={busy} onClick={() => assign({ person_id: f.alt_person_id! })}>
                    It's {f.alt_name}
                  </button>
                  <button className="t-btn" disabled={busy} onClick={() => run(() => api.rejectFaces([f.id]))}>
                    Neither
                  </button>
                </>
              ) : (
                <>
                  {twinsOf(f.person_id).map((t) => (
                    <button key={t.id} className="t-btn" disabled={busy} onClick={() => assign({ person_id: f.person_id!, alt_person_id: t.id })}>
                      {pairLabel(f.person_name!, t.name)}
                    </button>
                  ))}
                  <button className="t-btn" disabled={busy} onClick={() => run(() => api.rejectFaces([f.id]))}>
                    Not {f.person_name}
                  </button>
                </>
              )}
              <button className="t-btn" onClick={() => (onNameSheet ? (primeKeyboard(), onNameSheet(f.id, { kind: "name" })) : setRenaming(true))}>
                Rename
              </button>
              {!f.alt_person_id && (
                <button className="t-btn" title="One of two people, not sure which (twins)"
                  onClick={() => (onNameSheet && f.person_id
                    ? (primeKeyboard(), onNameSheet(f.id, { kind: "or", personId: f.person_id, personName: f.person_name ?? "" }))
                    : setOrOpen((o) => !o))}>
                  Or…
                </button>
              )}
              {settled && (
                <button className="t-btn t-btn--plain" onClick={() => (setOpen(false), setOrOpen(false))} aria-expanded>
                  Done
                </button>
              )}
            </div>
            {orOpen && (
              <NameField
                autoFocus
                busy={busy}
                placeholder={`${f.person_name} or who?`}
                onName={(alt_name) => assign({ person_id: f.person_id!, alt_name }).then(() => setOrOpen(false))}
              />
            )}
          </>
        ) : onNameSheet ? (
          sheetField("Who is this?", { kind: "name" })
        ) : (
          <NameField
            busy={busy}
            autoFocus={renaming || justDrawn}
            placeholder={renaming ? "Rename to…" : "Who is this?"}
            rememberAs={`t-face-name:${f.id}`}
            onName={(name) => assign({ name })}
            onPair={assign}
          />
        )}
        {zoomPhoto && !f.ignored && (guess || !named || renaming) && <FaceZoomControls face={f} photo={zoomPhoto} />}
        {f.source === "drawn" ? (
          // A box you drew: take it away (Undo brings it back).
          <button className="t-link t-small" disabled={busy} onClick={() => run(() => api.deleteFace(f.id))}>
            Remove this box
          </button>
        ) : !f.ignored && (
          <button className="t-link t-small" disabled={busy} onClick={() => run(() => api.ignoreFaces([f.id]))}>
            Ignore (stranger or not a face)
          </button>
        )}
        {error && <p className="t-error">{error}</p>}
      </div>
    </div>
  );
}

/** "Zoom in" under a naming box: the face and its surroundings, bigger, with Closer / Wider. */
function FaceZoomControls({ face, photo }: { face: Face; photo: ZoomPhoto }) {
  const [context, setContext] = useState<number | null>(null); // face-sizes across; null = closed
  // As wide as the row has room for (a phone's sheet or an iPad's side panel), at most 240px.
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState(0);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const fit = () => setSize(Math.min(240, el.clientWidth));
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [context === null]);
  if (context === null)
    return (
      <button className="t-btn" onClick={() => setContext(3)}>
        Zoom in
      </button>
    );
  return (
    <div className="t-facezoom" ref={box}>
      {size > 0 && <FaceZoom src={photo.src} face={face} aspect={photo.aspect} context={context} size={size} />}
      <div className="t-face__actions">
        <button className="t-btn" onClick={() => setContext((c) => Math.max(1.5, (c ?? 3) / 1.5))} disabled={context <= 1.5}>
          ＋ Closer
        </button>
        <button className="t-btn" onClick={() => setContext((c) => Math.min(10, (c ?? 3) * 1.5))} disabled={context >= 10}>
          − Wider
        </button>
        <button className="t-btn t-btn--plain" onClick={() => setContext(null)}>
          Hide zoom
        </button>
      </div>
    </div>
  );
}
