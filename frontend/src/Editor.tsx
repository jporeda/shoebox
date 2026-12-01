import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, type ParsedDate } from "./api";
import { useEventKinds, useLocations, usePlaces, useUpdatePhotos } from "./hooks";
import { isTypingTarget } from "./keys";

function useParsedDate(text: string): ParsedDate | null {
  const [parsed, setParsed] = useState<ParsedDate | null>(null);
  useEffect(() => {
    if (!text.trim()) {
      setParsed(null);
      return;
    }
    const t = setTimeout(() => api.parseDate(text).then(setParsed).catch(() => setParsed(null)), 150);
    return () => clearTimeout(t);
  }, [text]);
  return parsed;
}

type Props = {
  ids: number[];
  /** Shown as a hint for the current value in single-photo mode. */
  currentDate?: string;
  currentEvent?: string | null;
  autoFocus?: boolean;
  compact?: boolean;
  /** Photo detail: a calendar for picking an exact day, pre-set to the photo's day when it has one. */
  currentExactDay?: string | null;
  datePicker?: boolean;
  /** Photo detail: the boxes start out holding the photo's own date and event (Apply is enabled
   *  once something changes), instead of empty with a "now …" hint. */
  initialDate?: string;
  initialKindId?: number | null;
  initialEventLabel?: string | null;
  /** The photo page has its own Left / Right rotate buttons. */
  showRotate?: boolean;
};

/** Date + event entry used by both the bulk bar and photo detail. */
export function DateEventEditor({
  ids, currentDate, currentEvent, autoFocus, compact, currentExactDay, datePicker,
  initialDate = "", initialKindId = null, initialEventLabel = null, showRotate = true,
}: Props) {
  const startKind = initialKindId != null ? String(initialKindId) : "";
  const startLabel = initialEventLabel ?? "";
  const [date, setDate] = useState(initialDate);
  const [kindId, setKindId] = useState<string>(startKind);
  const [label, setLabel] = useState(startLabel);
  const [error, setError] = useState("");
  const parsed = useParsedDate(date);
  const kinds = useEventKinds();
  const update = useUpdatePhotos();
  const qc = useQueryClient();
  const dateRef = useRef<HTMLInputElement>(null);

  // Another photo, or this one's date or event changed (e.g. after Apply or Undo): start over.
  useEffect(() => {
    setDate(initialDate);
    setKindId(startKind);
    setLabel(startLabel);
    setError("");
  }, [ids.join(","), initialDate, startKind, startLabel]);

  useEffect(() => {
    const focusDate = (e: KeyboardEvent) => {
      if (e.key === "y" && !isTypingTarget(e)) {
        e.preventDefault();
        dateRef.current?.focus();
      }
    };
    window.addEventListener("keydown", focusDate);
    return () => window.removeEventListener("keydown", focusDate);
  }, []);

  const run = async (body: Parameters<typeof update.mutateAsync>[0]) => {
    setError("");
    try {
      await update.mutateAsync(body);
      setDate(initialDate);
      setLabel(startLabel);
      setKindId(startKind);
      dateRef.current?.blur();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };

  // Only what was changed is sent, so re-applying an unchanged date doesn't change where it came from.
  const dateChanged = date.trim() !== initialDate.trim();
  const eventChanged = kindId !== startKind || label.trim() !== startLabel.trim();
  const apply = () => {
    if (!(dateChanged && date.trim()) && !(eventChanged && kindId)) return;
    run({
      ids,
      date: dateChanged && date.trim() ? date.trim() : undefined,
      event_kind_id: eventChanged && kindId ? Number(kindId) : undefined,
      event_label: eventChanged ? label.trim() || undefined : undefined,
    });
  };

  const addKind = async () => {
    const name = window.prompt("New event type (e.g. Family reunion)")?.trim();
    if (!name) return;
    try {
      const k = await api.addEventKind(name);
      await qc.invalidateQueries({ queryKey: ["eventKinds"] });
      setKindId(String(k.id));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };

  const dateOk = !dateChanged || date.trim() === "" || parsed?.ok === true;
  const canApply = dateOk && ((dateChanged && date.trim() !== "") || (eventChanged && kindId !== ""));

  return (
    <div className={`editor ${compact ? "editor--compact" : ""}`}>
      <form
        className="editor__row"
        onSubmit={(e) => {
          e.preventDefault();
          if (canApply) apply();
        }}
      >
        <label className="field">
          <span className="field__label">
            Date {currentDate && !initialDate ? <em className="muted">now {currentDate}</em> : null}
          </span>
          <input
            ref={dateRef}
            autoFocus={autoFocus}
            value={date}
            onChange={(e) => setDate(e.target.value)}
            onKeyDown={(e) => e.key === "Escape" && (e.currentTarget.blur(), setDate(""))}
            placeholder="1987 · 1987-06 · 1980s · 1985-1988 · ~1987"
            aria-invalid={parsed?.ok === false}
          />
          <span className={`field__hint ${parsed?.ok === false ? "is-error" : ""}`}>
            {parsed && dateChanged ? (parsed.ok ? `→ ${parsed.label}` : parsed.error) : " "}
          </span>
        </label>
        {datePicker && (
          <label className="field">
            <span className="field__label">Exact day</span>
            <input
              type="date"
              className="editor__daypicker"
              min="1850-01-01"
              max={new Date().toISOString().slice(0, 10)}
              // What's typed (when it's a whole day), else the photo's own day, else empty.
              value={/^\d{4}-\d{2}-\d{2}$/.test(date.trim()) ? date.trim() : !date.trim() ? currentExactDay ?? "" : ""}
              onChange={(e) => e.target.value && setDate(e.target.value)}
            />
            <span className="field__hint">&nbsp;</span>
          </label>
        )}
        <label className="field">
          <span className="field__label">
            Add event {currentEvent && initialKindId == null ? <em className="muted">now {currentEvent}</em> : null}
          </span>
          <div className="field__inline">
            <select value={kindId} onChange={(e) => (setKindId(e.target.value), setLabel(""))}>
              <option value="">—</option>
              {kinds.data?.map((k) => (
                <option key={k.id} value={k.id}>
                  {k.name}
                </option>
              ))}
            </select>
            <button type="button" className="btn btn--ghost" onClick={addKind} title="Add an event type">
              +
            </button>
          </div>
          <span className="field__hint">&nbsp;</span>
        </label>
        {kindId && (
          <label className="field">
            <span className="field__label">Label (optional)</span>
            <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Sam's 5th birthday" />
            <span className="field__hint">&nbsp;</span>
          </label>
        )}
        <div className="field field--actions">
          <span className="field__label">&nbsp;</span>
          <button className="btn btn--primary" disabled={!canApply || update.isPending} type="submit">
            Apply{ids.length > 1 ? ` to ${ids.length}` : ""}
          </button>
          <span className="field__hint">&nbsp;</span>
        </div>
      </form>
      <div className="editor__row editor__row--secondary">
        <button className="btn btn--ghost" onClick={() => run({ ids, clear_date: true })} disabled={update.isPending}>
          Clear date
        </button>
        <button className="btn btn--ghost" onClick={() => run({ ids, clear_event: true })} disabled={update.isPending}>
          Clear events
        </button>
        {showRotate && (
          <>
            <button className="btn btn--ghost" onClick={() => run({ ids, rotate_by: 270 })} title="Rotate left (Shift+R)">
              ⟲ Rotate left
            </button>
            <button className="btn btn--ghost" onClick={() => run({ ids, rotate_by: 90 })} title="Rotate right (R)">
              ⟳ Rotate right
            </button>
          </>
        )}
        {error && <span className="error">{error}</span>}
      </div>
    </div>
  );
}

type PlaceFields = { location: string; country: string; state: string; city: string };
const PLACE_FIELDS: { key: keyof PlaceFields; label: string; hint: string }[] = [
  // A general area rather than a town: exported as a keyword, not a map location.
  { key: "location", label: "Location", hint: "e.g. Cape Cod" },
  { key: "country", label: "Country", hint: "e.g. United States" },
  { key: "state", label: "State", hint: "e.g. Massachusetts" },
  { key: "city", label: "City", hint: "e.g. Salem" },
];

/** Location (a general area) and country / state / city for one photo (pre-filled) or a selection (blank = leave as is). Suggests
 *  places already used; only fields you change are sent, so a blank field in bulk changes nothing. */
export function PlaceEditor({ ids, current, compact }: { ids: number[]; current?: Partial<Record<keyof PlaceFields, string | null>>; compact?: boolean }) {
  const initial: PlaceFields = {
    location: current?.location ?? "", country: current?.country ?? "", state: current?.state ?? "", city: current?.city ?? "",
  };
  const [values, setValues] = useState<PlaceFields>(initial);
  const [error, setError] = useState("");
  const places = usePlaces();
  const locations = useLocations();
  const update = useUpdatePhotos();
  const key = `${ids.join(",")}|${initial.location}|${initial.country}|${initial.state}|${initial.city}`;
  useEffect(() => {
    setValues(initial);
    setError("");
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  const changed = PLACE_FIELDS.filter(({ key: k }) => values[k].trim() !== initial[k].trim());
  // Suggestions narrow to what fits the fields already typed (a state within the chosen country, …).
  const options = (k: keyof PlaceFields) => {
    if (k === "location") return locations.data ?? [];
    const rows = (places.data ?? []).filter(
      (p) => (k === "country" || !values.country || p.country === values.country) && (k !== "city" || !values.state || p.state === values.state),
    );
    return [...new Set(rows.map((p) => p[k]).filter((v): v is string => !!v))];
  };
  const save = async (body: Partial<PlaceFields>) => {
    setError("");
    try {
      await update.mutateAsync({ ids, ...body });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const listId = (k: string) => `place-${k}-${ids[0] ?? "x"}`;
  return (
    <form
      className={`editor__row place-editor ${compact ? "editor--compact" : ""}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (changed.length) save(Object.fromEntries(changed.map(({ key: k }) => [k, values[k].trim()])));
      }}
    >
      {PLACE_FIELDS.map(({ key: k, label, hint }) => (
        <label className="field" key={k}>
          <span className="field__label">{label}</span>
          <input
            list={listId(k)}
            title={k === "location" ? "A general area (Cape Cod, Grandma's farm): exported as a keyword" : undefined}
            value={values[k]}
            onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))}
            placeholder={current ? hint : "leave as is"}
            autoComplete="off"
            autoCapitalize="words"
          />
          <datalist id={listId(k)}>
            {options(k).map((o) => (
              <option key={o} value={o} />
            ))}
          </datalist>
        </label>
      ))}
      <div className="field field--actions">
        <span className="field__label">&nbsp;</span>
        <span className="field__inline">
          <button className="btn btn--primary" type="submit" disabled={!changed.length || update.isPending}>
            Set place{ids.length > 1 ? ` on ${ids.length}` : ""}
          </button>
          <button
            className="btn btn--ghost"
            type="button"
            disabled={update.isPending || (!!current && !initial.location && !initial.country && !initial.state && !initial.city)}
            onClick={() => save({ location: "", country: "", state: "", city: "" })}
          >
            Clear place
          </button>
        </span>
      </div>
      {error && <span className="error">{error}</span>}
    </form>
  );
}
