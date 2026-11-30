import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError, faceUrl, pairLabel, type Face } from "../src/api";
import { FaceZoom } from "../src/FaceZoom";
import { maidenForm, usePeople, useTwins } from "../src/peopleData";
import { guessOf, guessQuestion, useRefreshFaces, type ZoomPhoto } from "./faces";

/** What the sheet names: a face ("Who is this?", "Rename to…"), or the second of two people on a
 *  face already named ("Ana or who?", twins). */
export type NameMode = { kind: "name" } | { kind: "or"; personId: number; personName: string };

/** iOS only raises the keyboard from the tap itself, and the sheet's box doesn't exist yet when the
 *  tap happens: focus a hidden box now (in the tap), and the sheet's box takes the focus over, keyboard
 *  and all, as soon as it's there. */
let proxy: HTMLInputElement | null = null;
export function primeKeyboard() {
  if (!proxy) {
    proxy = document.createElement("input");
    proxy.setAttribute("aria-hidden", "true");
    proxy.tabIndex = -1;
    Object.assign(proxy.style, { position: "fixed", top: "0", left: "0", width: "1px", height: "1px", opacity: "0", fontSize: "16px", border: "0", padding: "0" });
    document.body.appendChild(proxy);
  }
  proxy.focus({ preventScroll: true });
}

/** The part of the screen the keyboard leaves free (iOS doesn't shrink the page for it). */
function useVisibleArea() {
  const read = () => ({ height: window.visualViewport?.height ?? innerHeight, top: window.visualViewport?.offsetTop ?? 0 });
  const [area, setArea] = useState(read);
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const on = () => setArea(read());
    vv.addEventListener("resize", on);
    vv.addEventListener("scroll", on);
    return () => (vv.removeEventListener("resize", on), vv.removeEventListener("scroll", on));
  }, []);
  return area;
}

/** Naming faces on a phone (Rosie's design): a sheet over everything, sized to the space above the
 *  keyboard, with the face big, the name box, and the people you can pick as big rows. Naming one
 *  moves on to the next unknown face in `queue`; after the last it closes. A history step, so Back
 *  closes it too. */
export function NamingSheet({ queue, start = 0, faces, photo, mode, onClose }: {
  /** Face ids to name, in order (the one tapped first, then the photo's other unknown faces). */
  queue: number[];
  start?: number;
  faces: Face[];
  photo: ZoomPhoto;
  mode: NameMode;
  onClose: () => void;
}) {
  const [index, setIndex] = useState(start);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [context, setContext] = useState(3); // face-sizes across the zoomed face; a tap toggles closer
  const people = usePeople();
  const { twinsOf } = useTwins();
  const refresh = useRefreshFaces();
  const area = useVisibleArea();
  const input = useRef<HTMLInputElement>(null);
  const closed = useRef(false);
  const face = faces.find((f) => f.id === queue[index]);

  // Back (the phone's, or a swipe) closes the sheet; closing it otherwise takes its history step back.
  useEffect(() => {
    history.pushState({ ...(history.state ?? {}), shoeboxNaming: true }, "");
    const onPop = () => {
      if (!history.state?.shoeboxNaming && !closed.current) (closed.current = true), onClose();
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const close = () => {
    if (closed.current) return;
    closed.current = true;
    if (history.state?.shoeboxNaming) history.back();
    onClose();
    window.scrollTo(0, 0); // iOS can leave the page panned after the keyboard goes
  };
  useLayoutEffect(() => input.current?.focus({ preventScroll: true }), [index]);

  const next = () => {
    setText("");
    setError("");
    setContext(3);
    if (index + 1 < queue.length) setIndex(index + 1);
    else close();
  };
  const run = async (fn: () => Promise<unknown>) => {
    if (!face) return;
    setBusy(true);
    setError("");
    try {
      await fn();
      refresh();
      next();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const assign = (who: Parameters<typeof api.assignFaces>[1]) => run(() => api.assignFaces([face!.id], who));
  // In "Ana or who?", picking someone makes the face one of the two.
  const pick = (personId: number) => (mode.kind === "or" ? assign({ person_id: mode.personId, alt_person_id: personId }) : assign({ person_id: personId }));

  // People to pick, filtered by what's typed; twins as one row of two halves (plus "either").
  const typed = text.trim().toLowerCase();
  const everyone = (people.data ?? []).filter((p) => !(mode.kind === "or" && p.id === mode.personId));
  const maidenOf = new Map(everyone.map((p) => [p.name, maidenForm(p)]));
  // A name matches what's typed, or its maiden form does ("Mary Jones" finds Mary Smith).
  const fits = (name: string) => !typed || [name, maidenOf.get(name) ?? name].some((n) => n.toLowerCase().includes(typed));
  const pairs: { a: (typeof everyone)[number]; b: (typeof everyone)[number] }[] = [];
  const inPair = new Set<number>();
  if (mode.kind === "name")
    for (const p of everyone)
      for (const t of twinsOf(p.id))
        if (!inPair.has(p.id) && !inPair.has(t.id) && everyone.some((x) => x.id === t.id)) {
          const [a, b] = [p, everyone.find((x) => x.id === t.id)!].sort((x, y) => x.name.localeCompare(y.name));
          pairs.push({ a, b });
          inPair.add(a.id).add(b.id);
        }
  const singles = everyone.filter((p) => !inPair.has(p.id) && fits(p.name));
  const pairRows = pairs.filter(({ a, b }) => fits(a.name) || fits(b.name) || fits(pairLabel(a.name, b.name)));
  const exact = everyone.find((p) => p.name.toLowerCase() === typed);
  const exactPair = pairs.find(({ a, b }) => [pairLabel(a.name, b.name), pairLabel(b.name, a.name)].some((l) => l.toLowerCase() === typed));
  const guess = face && mode.kind === "name" ? guessOf(face) : null;
  const submit = () => {
    if (!typed) return;
    if (exactPair) return assign({ person_id: exactPair.a.id, alt_person_id: exactPair.b.id });
    if (exact) return pick(exact.id);
    return mode.kind === "or" ? assign({ person_id: mode.personId, alt_name: text.trim() }) : assign({ name: text.trim() });
  };

  // Swipe the header down to close, like a sheet.
  const swipe = useRef<number | null>(null);
  if (!face) return null;
  const W = photo.aspect;
  return (
    <div className="t-namer" role="dialog" aria-modal="true" aria-label="Name this face" style={{ top: area.top, height: area.height }}>
      <div className="t-namer__head"
        onPointerDown={(e) => (swipe.current = e.clientY)}
        onPointerUp={(e) => (swipe.current !== null && e.clientY - swipe.current > 70 && close(), (swipe.current = null))}>
        <button type="button" className="t-btn t-btn--plain" onClick={close}>Cancel</button>
        <span className="t-namer__count">
          {mode.kind === "or" ? `${mode.personName} or who?` : queue.length > 1 ? `Face ${index + 1} of ${queue.length}` : "Who is this?"}
        </span>
        <button type="button" className="t-btn t-btn--plain t-namer__ignore" disabled={busy} onClick={() => run(() => api.ignoreFaces([face.id]))}
          title="A stranger, or not a face">
          Ignore
        </button>
      </div>
      <div className="t-namer__face">
        <button type="button" className="t-namer__zoom" onClick={() => setContext((c) => (c === 3 ? 1.6 : 3))}
          aria-label={context === 3 ? "Zoom in on the face" : "Show more around the face"}>
          <FaceZoom src={photo.src} face={face} aspect={W} context={context} size={112} />
        </button>
        {/* The whole photo, small, with this face ringed: which one it is. */}
        <div className="t-namer__thumb" style={{ width: Math.min(112 * W, 180), height: Math.min(112 * W, 180) / W }} aria-hidden>
          <img src={photo.src} alt="" />
          <span style={{ left: `${face.x * 100}%`, top: `${face.y * 100}%`, width: `${face.w * 100}%`, height: `${face.h * 100}%` }} />
        </div>
      </div>
      <form className="t-namer__input" onSubmit={(e) => (e.preventDefault(), submit())}>
        <input ref={input} value={text} onChange={(e) => setText(e.target.value)} placeholder={mode.kind === "or" ? "The other one…" : "Type a name"}
          autoCorrect="off" autoComplete="off" spellCheck={false} autoCapitalize="words" enterKeyHint="done" aria-label="Name" />
        <button className="t-btn t-btn--primary" disabled={busy || !typed}>Name</button>
      </form>
      {error && <p className="t-error t-namer__error">{error}</p>}
      <ul className="t-namer__list" aria-label="People">
        {guess && (!typed || guess.name.toLowerCase().includes(typed)) && (
          <li>
            <button type="button" className="t-namer__row is-guess" disabled={busy} onClick={() => run(() => api.acceptFaces([face.id]))}>
              <span className="t-namer__avatar t-namer__avatar--guess" aria-hidden>?</span>
              <span>{guessQuestion(guess.name, face.confidence)}</span>
            </button>
          </li>
        )}
        {pairRows.map(({ a, b }) => (
          <li key={`p${a.id}-${b.id}`} className="t-namer__pair">
            {[a, b].map((p) => (
              <button key={p.id} type="button" className="t-namer__row" disabled={busy} onClick={() => pick(p.id)}>
                {p.cover_face_id ? <img className="t-namer__avatar" src={faceUrl(p.cover_face_id)} alt="" /> : <span className="t-namer__avatar" aria-hidden />}
                <span>{p.name}</span>
              </button>
            ))}
            <button type="button" className="t-namer__either" disabled={busy} onClick={() => assign({ person_id: a.id, alt_person_id: b.id })}
              aria-label={`${pairLabel(a.name, b.name)}: one of the two, not sure which`}>
              either
            </button>
          </li>
        ))}
        {singles.map((p) => (
          <li key={p.id}>
            <button type="button" className="t-namer__row" disabled={busy} onClick={() => pick(p.id)}>
              {p.cover_face_id ? <img className="t-namer__avatar" src={faceUrl(p.cover_face_id)} alt="" /> : <span className="t-namer__avatar" aria-hidden />}
              <span>{mode.kind === "or" ? pairLabel(mode.personName, p.name) : p.name}</span>
              {p.maiden_name && <span className="t-muted t-small t-namer__nee">née {p.maiden_name}</span>}
            </button>
          </li>
        ))}
        {typed && !exact && !exactPair && (
          <li>
            <button type="button" className="t-namer__row is-new" disabled={busy} onClick={submit}>
              <span className="t-namer__avatar t-namer__avatar--new" aria-hidden>＋</span>
              <span>Add “{text.trim()}” as a new person</span>
            </button>
          </li>
        )}
      </ul>
    </div>
  );
}
