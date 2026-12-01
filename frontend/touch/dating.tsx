import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, type BulkUpdate, type PhotoDetail } from "../src/api";
import { useEventInstances, useEventKinds, useRecentYears, useUpdatePhotos } from "../src/hooks";
import { OPEN_ESTIMATE, OPEN_EXACT, useSwitch } from "./settings";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Where a photo's date came from, in words. */
export const DATE_SOURCE: Record<string, string> = {
  manual: "set by you",
  accepted: "accepted estimate",
  back: "from the back",
  event: "from the event",
  inferred: "estimated",
};

function useApply(ids: number[], onDone?: () => void) {
  const update = useUpdatePhotos();
  const [error, setError] = useState("");
  const apply = async (body: Omit<BulkUpdate, "ids">) => {
    setError("");
    try {
      await update.mutateAsync({ ids, ...body });
      onDone?.();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  return { apply, busy: update.isPending, error };
}

/** Dating with big buttons: the estimate, nearby photos' dates and the previous photo's date, then
 *  two boxes: Estimate (earliest and latest year, the months it could be) and Exact (year, month,
 *  day, or pick a day on the calendar). Each box starts open if the Advanced tab says so. */
export function DatePanel({ ids, photo, previous, onDone, showNow = true, slot = "viewer" }: {
  ids: number[];
  /** Which screen this is (the photo viewer, the Date queue, a selection): each keeps its own
   *  suggestions, since the Date queue stays open under a photo opened from it. */
  slot?: "viewer" | "queue" | "selection";
  /** Repeat the photo's current date at the top (off where it's already on screen). */
  showNow?: boolean;
  /** One photo: its date, estimate and nearby dates. Absent for a selection of several. */
  photo?: PhotoDetail;
  /** The date of the photo before this one in the list, if it has one ("Same as previous"). */
  previous?: string | null;
  onDone?: () => void;
}) {
  const { apply, busy, error } = useApply(ids, onDone);
  const confirmed = photo?.status === "reviewed";
  const [openEstimate] = useSwitch(OPEN_ESTIMATE);
  const [openExact] = useSwitch(OPEN_EXACT);
  // Ready-made dates, each in the box it belongs to: the app's estimate in Estimate; a nearby photo's
  // date or the previous photo's in Exact when it's a year, month or day, else in Estimate.
  const boxOf = (label: string): "exact" | "estimate" => (/^\d{4}(-\d{2}(-\d{2})?)?$/.test(label) ? "exact" : "estimate");
  const suggestions: Suggestion[] = [];
  if (photo && photo.status === "inferred" && photo.inferred_label)
    suggestions.push({ key: "app", box: "estimate", label: `≈${photo.inferred_label}`, sub: "", // the ≈ says it's the app's guess
      why: photo.inferred_source ?? "", body: { date: photo.inferred_label, date_source: "accepted" } });
  if (!confirmed) {
    for (const n of photo?.nearby_dates ?? [])
      suggestions.push({ key: `n${n.photo_id}`, box: boxOf(n.label), label: n.label, body: { date: n.label, date_source: "accepted" },
        sub: n.offset < 0 ? `${-n.offset} before` : `${n.offset} after`,
        why: n.offset < 0 ? `the date of the photo ${-n.offset} before this one` : `the date of the photo ${n.offset} after this one` });
    if (previous && !photo?.nearby_dates.some((n) => n.label === previous))
      suggestions.push({ key: "prev", box: boxOf(previous), label: previous, sub: "previous", why: "the same date as the previous photo",
        body: { date: previous } });
  }

  // Kept as they were when the photo came up, until another photo (or a reload): saving a date
  // mustn't make them vanish or the box jump shut under your finger. Switching tabs keeps them too.
  const key = ids.join(",");
  const last = lastSuggestions.get(slot);
  if (last?.key !== key && (photo || ids.length > 1 || !ids.length)) lastSuggestions.set(slot, { key, list: suggestions });
  const kept = lastSuggestions.get(slot)?.key === key ? lastSuggestions.get(slot)!.list : suggestions;
  // A box with suggestions starts open, so one tap still dates the photo.
  const forEstimate = kept.filter((x) => x.box === "estimate");
  const forExact = kept.filter((x) => x.box === "exact");

  return (
    <div className="t-date">
      {photo && showNow && (
        <p className="t-date__now">
          {photo.date_label ? (
            <>
              <b className={`t-status-${photo.status}`}>{photo.date_label}</b>{" "}
              <span className="t-muted">{DATE_SOURCE[photo.date_source ?? ""] ?? ""}</span>
            </>
          ) : (
            <span className="t-muted">No date yet</span>
          )}
        </p>
      )}
      {/* Keyed by the photos: the next photo starts from its own date, with the boxes open or folded as the Advanced
          tab's switches say (suggestions or not). */}
      <EstimateBox key={`e${ids.join(",")}:${openEstimate}`} trusted={photo?.trusted ?? null}
        open={openEstimate} busy={busy} apply={apply}
        now={photo ? estimateNow(photo) : undefined}
        suggest={<Suggestions list={forEstimate} busy={busy} apply={apply} />} />
      <ExactBox key={`x${ids.join(",")}:${openExact}`} trusted={photo?.trusted ?? null}
        open={openExact} busy={busy} apply={apply}
        now={photo ? exactNow(photo) : undefined}
        suggest={<Suggestions list={forExact} busy={busy} apply={apply} />} />
      {confirmed && (
        <button className="t-btn t-btn--danger-text t-date__clear" disabled={busy} onClick={() => apply({ clear_date: true })}>
          Clear date
        </button>
      )}
      {error && <p className="t-error">{error}</p>}
    </div>
  );
}

type Trusted = NonNullable<PhotoDetail["trusted"]>;

/** The suggestions shown for the photo on screen, per screen (see DatePanel): replaced only by
 *  another photo's. Gone on a reload. */
const lastSuggestions = new Map<string, { key: string; list: Suggestion[] }>();

/** A ready-made date inside a box: one tap sets it. `sub`: a word or two on where it's from;
 *  `why`: the whole story (read out by VoiceOver, and shown on a long press as the tooltip). */
type Suggestion = { key: string; box: "estimate" | "exact"; label: string; sub: string; why: string; body: Omit<BulkUpdate, "ids"> };

/** Suggested dates as a row of small buttons, like Location's recent places. */
function Suggestions({ list, busy, apply }: { list: Suggestion[]; busy: boolean; apply: (b: Omit<BulkUpdate, "ids">) => Promise<void> }) {
  if (!list.length) return null;
  return (
    <div className="t-chips t-suggest" aria-label="Suggested dates">
      {list.map((x) => (
        <button key={x.key} type="button" className="t-chip t-suggest__chip" disabled={busy} title={x.why}
          aria-label={`${x.label.replace("≈", "about ")}, ${x.why}`} onClick={() => apply(x.body)}>
          {x.label}{x.sub && <span className="t-suggest__sub"> {x.sub}</span>}
        </button>
      ))}
    </div>
  );
}

/** A date as ISO 8601, only the parts that are set: 2000, 2000-06, 2000-06-14 (Rosie's call: the
 *  same short form as the rest of the app, and nothing to decode). */
const iso = (y: number, m?: number | null, d?: number | null) =>
  [String(y), m ? String(m).padStart(2, "0") : null, m && d ? String(d).padStart(2, "0") : null].filter(Boolean).join("-");
const isExact = (t: Trusted) => !t.months && (t.precision === "day" || t.precision === "month" || t.precision === "year");
/** Hyphens that never break a date across lines (U+2011 looks the same). */
const keep = (t: string) => t.replace(/(\d)-(\d)/g, "$1\u2011$2");

/** What each box's heading says for a photo: its date now. `set`: a person set it (shown bold and
 *  dark); otherwise it's a placeholder ("not set", the app's guess). `spoken`: for VoiceOver. */
type Now = { text: string; set: boolean; spoken?: string };

/** A range "A – B" (and months), read aloud as "A to B". */
function rough(from: string, to: string | null, months?: string | null): Now {
  const text = (to ? `${keep(from)} – ${keep(to)}` : keep(from)) + (months ? ` · ${months}` : "");
  const spoken = (to ? `${from} to ${to}` : from) + (months ? `, ${months}` : "");
  return { text, set: true, spoken };
}

/** The app's own estimate, from its label ("1984-1986", "1985-06", "1980s", "… · Jun–Aug"). */
function ofLabel(label: string): { text: string; spoken: string } {
  const [base, months] = label.replace(/^≈/, "").split(" · ");
  const m = base.trim().match(/^(\d{4})-(\d{4})$/);
  const r = m ? rough(m[1], m[2], months) : rough(base.trim(), null, months);
  return { text: r.text, spoken: r.spoken! };
}

function exactNow(p: PhotoDetail): Now {
  if (!p.trusted || !isExact(p.trusted)) return { text: "not set", set: false };
  const text = iso(p.trusted.year, p.trusted.month, p.trusted.day);
  return { text: keep(text), set: true, spoken: text };
}
function estimateNow(p: PhotoDetail): Now {
  const t = p.trusted;
  if (t && !isExact(t)) {
    const months = t.months ? monthsText(t.months) : null;
    return t.precision === "decade" ? rough(`${t.year}s`, null, months)
      : t.min != null && t.max != null && t.min !== t.max ? rough(String(t.min), String(t.max), months)
      : rough(String(t.year), null, months);
  }
  if (!t && p.status === "inferred" && p.inferred_label) {
    const g = ofLabel(p.inferred_label);
    return { text: `≈ ${g.text} (the app's guess)`, set: false, spoken: `the app's guess: about ${g.spoken}` };
  }
  return { text: "not set", set: false };
}
type Apply = (body: Omit<BulkUpdate, "ids">) => Promise<void>;
const yearOk = (t: string) => /^\d{4}$/.test(t.trim()) && +t >= 1850 && +t <= new Date().getFullYear();

/** A box that folds open and shut: the heading shows what it's for. */
function Fold({ title, hint, open, children }: { title: string; hint: string | Now; open: boolean; children: React.ReactNode }) {
  const now = typeof hint === "string" ? { text: hint, set: false } : hint;
  return (
    <details className="t-fold" open={open}>
      <summary>
        <span className="t-fold__title">{title}</span>{" "}
        <span className={now.set ? "t-fold__now is-set" : "t-muted t-small"} aria-label={now.spoken}>{now.text}</span>
      </summary>
      <div className="t-fold__body">{children}</div>
    </details>
  );
}

/** A four-digit year, with the number keypad. */
function YearInput({ label, value, onChange, onDone }: { label: string; value: string; onChange: (v: string) => void; onDone?: () => void }) {
  return (
    <label className="t-field">
      <span className="t-field__label">{label}</span>
      <input inputMode="numeric" pattern="[0-9]*" maxLength={4} placeholder="e.g. 1985" autoComplete="off" enterKeyHint="done"
        value={value} onChange={(e) => onChange(e.target.value.replace(/\D/g, ""))}
        onKeyDown={(e) => e.key === "Enter" && onDone?.()}
        aria-invalid={value !== "" && !yearOk(value)} />
    </label>
  );
}

/** The Exact box's Year: type it (number keypad), or pick one used before from its own list, the
 *  most recently used first, narrowing to the ones that start with what's typed. */
function YearCombo({ value, onChange, onPick, onDone }: {
  value: string;
  /** Typing (saved when you leave the field). */
  onChange: (v: string) => void;
  /** A year picked from the list (saved right away). */
  onPick: (v: string) => void;
  /** Enter in the field. */
  onDone: () => void;
}) {
  const recent = useRecentYears();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("pointerdown", away, true);
    return () => document.removeEventListener("pointerdown", away, true);
  }, [open]);
  const all = recent.data ?? [];
  const shown = value && !all.includes(Number(value)) ? all.filter((y) => String(y).startsWith(value)) : all;
  return (
    <div className="t-field t-combo" ref={box}>
      <label className="t-field__label" htmlFor="t-exact-year">Year</label>
      <div className="t-combo__box">
        <input id="t-exact-year" inputMode="numeric" pattern="[0-9]*" maxLength={4} placeholder="e.g. 1985" autoComplete="off"
          enterKeyHint="done" role="combobox" aria-expanded={open} aria-controls="t-exact-year-list" value={value}
          aria-invalid={value !== "" && !yearOk(value)}
          onChange={(e) => (onChange(e.target.value.replace(/\D/g, "")), setOpen(true))}
          onKeyDown={(e) => (e.key === "Escape" || e.key === "Enter") && (setOpen(false), e.key === "Enter" && onDone())} />
        {all.length > 0 && (
          <button type="button" className="t-combo__toggle" aria-label={open ? "Hide years used before" : "Show years used before"}
            aria-expanded={open} onPointerDown={(e) => e.preventDefault()} onClick={() => setOpen((o) => !o)}>
            {open ? "▴" : "▾"}
          </button>
        )}
      </div>
      {open && shown.length > 0 && (
        <ul id="t-exact-year-list" role="listbox" className="t-combo__list" aria-label="Years used before, most recent first">
          {shown.map((y) => (
            <li key={y}>
              <button type="button" role="option" aria-selected={String(y) === value}
                onPointerDown={(e) => e.preventDefault()} onClick={() => (onPick(String(y)), setOpen(false))}>
                {y}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Saves a box's date by itself: right away for a tap (a month, a recent year, a menu), or when you
 *  leave the fields after typing. Never the same value twice, and what's typed but not saved yet is
 *  saved if the box goes away first (swiping to the next photo). `start`: the value already saved. */
function useAutoSave(start: string, apply: Apply) {
  const saved = useRef(start);
  const pending = useRef<{ key: string; body: Omit<BulkUpdate, "ids"> } | null>(null);
  const commit = (key: string, body: Omit<BulkUpdate, "ids">) => {
    pending.current = null;
    if (!key || key === saved.current) return;
    saved.current = key;
    void apply(body);
  };
  useEffect(() => () => {
    const p = pending.current;
    if (p && p.key && p.key !== saved.current) void apply(p.body);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return {
    commit,
    /** The photo's date changed some other way (Clear date, a suggestion, Undo): that's what's saved
     *  now, and anything waiting is dropped. Without this, re-picking the old value would do nothing. */
    reset: (key: string) => void ((saved.current = key), (pending.current = null)),
    /** What this box last saved (or found saved). */
    current: () => saved.current,
    /** Typed but not saved yet (saved on leaving the fields, or if the box goes away). */
    later: (key: string, body: Omit<BulkUpdate, "ids">) => void (pending.current = { key, body }),
    /** A blur that leaves `group` altogether (not just moving to its next field) saves what's waiting. */
    leave: (e: React.FocusEvent, group: HTMLElement | null) => {
      if (group && e.relatedTarget instanceof Node && group.contains(e.relatedTarget)) return;
      const p = pending.current;
      if (p) commit(p.key, p.body);
    },
  };
}

/** Not sure of the date: earliest and latest year, and the months it could be. All optional, but a
 *  year is needed (months alone aren't a date). Saves by itself (useAutoSave). */
function EstimateBox({ trusted: t, open, busy, apply, now, suggest }: {
  trusted: Trusted | null;
  open: boolean;
  busy: boolean;
  apply: Apply;
  /** The photo's estimate now, for the heading (absent for several photos at once). */
  now?: Now;
  /** Ready-made dates that belong in this box, at its top. */
  suggest?: React.ReactNode;
}) {
  // From the photo's own date when it's a year, a range or a decade (with or without months).
  const fieldsOf = (t: Trusted | null) => {
    const rough = t && (t.precision === "year" || t.precision === "range" || t.precision === "decade" || t.precision === "month");
    return rough
      ? { from: String(t.min ?? t.year), to: t.max !== t.min ? String(t.max ?? "") : "", months: t.months ?? (t.month ? [t.month] : []) }
      : { from: "", to: "", months: [] as number[] };
  };
  const start = fieldsOf(t);
  const [from, setFrom] = useState(start.from);
  const [to, setTo] = useState(start.to);
  const [months, setMonths] = useState<number[]>(start.months);
  const group = useRef<HTMLDivElement>(null);
  const shape = (f: string, tt: string, ms: number[]) => {
    const years = [f, tt].filter((y) => y.trim() !== "");
    const valid = years.length > 0 && years.every(yearOk);
    const [a, b] = years.map(Number).sort((x, y) => x - y);
    const date = !valid ? "" : b === undefined || a === b ? String(a) : `${a}-${b}`;
    return { years, valid, date, key: date ? `${date}|${ms.join(",")}` : "", body: { date, months: ms.length ? ms : null } };
  };
  const here = shape(from, to, months);
  const auto = useAutoSave(shape(start.from, start.to, start.months).key, apply);
  // The photo's date as saved now; when it changes some other way, the fields follow it.
  const savedKey = shape(fieldsOf(t).from, fieldsOf(t).to, fieldsOf(t).months).key;
  useEffect(() => {
    if (savedKey === auto.current()) return; // this box's own save coming back
    const f = fieldsOf(t);
    setFrom(f.from);
    setTo(f.to);
    setMonths(f.months);
    auto.reset(savedKey);
  }, [savedKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const typed = (f: string, tt: string) => {
    const x = shape(f, tt, months);
    auto.later(x.key, x.body);
  };
  const toggle = (m: number) => {
    const next = months.includes(m) ? months.filter((x) => x !== m) : [...months, m].sort((x, y) => x - y);
    setMonths(next);
    const x = shape(from, to, next);
    if (x.valid) auto.commit(x.key, x.body);
  };
  return (
    <Fold title="Estimate" hint={now ?? "not sure of the date"} open={open}>
      {suggest}
      <div className="t-fold__years" ref={group} onBlur={(e) => auto.leave(e, group.current)}>
        <YearInput label="Earliest year" value={from} onChange={(v) => (setFrom(v), typed(v, to))} onDone={() => auto.leave({ relatedTarget: null } as React.FocusEvent, null)} />
        <YearInput label="Latest year" value={to} onChange={(v) => (setTo(v), typed(from, v))} onDone={() => auto.leave({ relatedTarget: null } as React.FocusEvent, null)} />
      </div>
      <span className="t-field__label">Months it could be</span>
      <div className="t-monthpick" role="group" aria-label="Months it could be">
        {MONTHS.map((m, i) => (
          <button key={m} type="button" className={`t-chip ${months.includes(i + 1) ? "is-on" : ""}`} aria-pressed={months.includes(i + 1)}
            disabled={busy} onClick={() => toggle(i + 1)}>
            {m}
          </button>
        ))}
      </div>
      {here.years.length > 0 && !here.valid ? <p className="t-error t-small">Years are 4 digits, 1850 to now.</p>
        : !here.years.length && months.length ? <p className="t-muted t-small">Add a year to save the months.</p>
        : <p className="t-muted t-small">Saved as you go.</p>}
    </Fold>
  );
}

/** "Jun–Aug, Dec", as the server writes it in date labels. */
function monthsText(ms: number[]): string {
  const runs: number[][] = [];
  for (const m of ms) runs.length && m === runs[runs.length - 1].at(-1)! + 1 ? runs[runs.length - 1].push(m) : runs.push([m]);
  return runs.map((r) => MONTHS[r[0] - 1] + (r.length > 1 ? `–${MONTHS[r[r.length - 1] - 1]}` : "")).join(", ");
}

/** Sure of the date: year, and the month and day if known. "Pick a date" fills all three. Saves by
 *  itself: a tap or a menu right away, a typed year when you leave it (useAutoSave). */
function ExactBox({ trusted: t, open, busy, apply, now, suggest }: {
  trusted: Trusted | null;
  open: boolean;
  busy: boolean;
  apply: Apply;
  /** The photo's exact date now, for the heading (absent for several photos at once). */
  now?: Now;
  /** Ready-made dates that belong in this box, at its top. */
  suggest?: React.ReactNode;
}) {
  const recent = useRecentYears();
  const fieldsOf = (t: Trusted | null) => {
    const exact = t && !t.months && (t.precision === "day" || t.precision === "month" || t.precision === "year");
    return exact ? { year: String(t.year), month: t.month ? String(t.month) : "", day: t.day ? String(t.day) : "" } : { year: "", month: "", day: "" };
  };
  const start = fieldsOf(t);
  const [year, setYear] = useState(start.year);
  const [month, setMonth] = useState(start.month);
  const [day, setDay] = useState(start.day);
  const pad = (n: string) => n.padStart(2, "0");
  const dateOf = (y: string, m: string, d: string) => {
    if (!yearOk(y)) return "";
    if (!m) return y;
    const last = new Date(+y, +m, 0).getDate(); // 31 Jan → February: the last day of February
    return !d ? `${y}-${pad(m)}` : `${y}-${pad(m)}-${pad(String(Math.min(+d, last)))}`;
  };
  const date = dateOf(year, month, day);
  const days = month && yearOk(year) ? new Date(+year, +month, 0).getDate() : 31;
  const auto = useAutoSave(dateOf(start.year, start.month, start.day), apply);
  // The photo's date as saved now; when it changes some other way, the fields follow it.
  const savedKey = (() => { const f = fieldsOf(t); return dateOf(f.year, f.month, f.day); })();
  useEffect(() => {
    if (savedKey === auto.current()) return; // this box's own save coming back
    const f = fieldsOf(t);
    setYear(f.year);
    setMonth(f.month);
    setDay(f.day);
    auto.reset(savedKey);
  }, [savedKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const group = useRef<HTMLDivElement>(null);
  /** Change any of the three and save it now (taps and menus). */
  const set = (y: string, m: string, d: string) => {
    setYear(y);
    setMonth(m);
    setDay(m ? d : "");
    const next = dateOf(y, m, m ? d : "");
    auto.commit(next, { date: next });
  };
  return (
    <Fold title="Exact" hint={now ?? "sure of the year (and maybe the day)"} open={open}>
      {suggest}
      <label className="t-btn t-daypick t-btn--block">
        📅 Pick a date…
        <input
          type="date"
          min="1850-01-01"
          max={new Date().toISOString().slice(0, 10)}
          value={date.length === 10 ? date : ""}
          disabled={busy}
          onChange={(e) => {
            const [y, m, d] = e.target.value.split("-");
            if (y) set(y, String(+m), String(+d));
          }}
        />
      </label>
      <div className="t-fold__exact" ref={group} onBlur={(e) => auto.leave(e, group.current)}>
        <YearCombo value={year} onPick={(y) => set(y, month, day)}
          onChange={(y) => (setYear(y), auto.later(dateOf(y, month, day), { date: dateOf(y, month, day) }))}
          onDone={() => auto.leave({ relatedTarget: null } as React.FocusEvent, null)} />
        <label className="t-field">
          <span className="t-field__label">Month</span>
          <select value={month} disabled={busy} onChange={(e) => set(year, e.target.value, day)}>
            <option value="">—</option>
            {MONTHS.map((m, i) => <option key={m} value={i + 1}>{m}</option>)}
          </select>
        </label>
        <label className="t-field">
          <span className="t-field__label">Day</span>
          <select value={day} disabled={busy || !month} onChange={(e) => set(year, month, e.target.value)}>
            <option value="">—</option>
            {Array.from({ length: days }, (_, i) => <option key={i} value={i + 1}>{i + 1}</option>)}
          </select>
        </label>
      </div>
      {/* The three years set most recently as exact dates: one tap sets it (keeping a month or day). */}
      {(recent.data?.length ?? 0) > 0 && (
        <div className="t-chips t-recent-years" aria-label="Recently used years">
          {recent.data!.slice(0, 3).map((y) => (
            <button key={y} type="button" className={`t-chip ${String(y) === year ? "is-on" : ""}`} aria-pressed={String(y) === year}
              disabled={busy} onClick={() => set(String(y), month, day)}>
              {y}
            </button>
          ))}
        </div>
      )}
      {year && !yearOk(year) ? <p className="t-error t-small">Years are 4 digits, 1850 to now.</p>
        : (month || day) && !year ? <p className="t-muted t-small">Add a year to save the month and day.</p>
        : <p className="t-muted t-small">Saved as you go.</p>}
    </Fold>
  );
}

/** Event chips (Christmas, Birthday, …), any number on: a tap turns one on (adds it) or off. */
export function EventPanel({ ids, photo, onDone }: { ids: number[]; photo?: PhotoDetail; onDone?: () => void }) {
  const kinds = useEventKinds();
  const instances = useEventInstances();
  const qc = useQueryClient();
  const { apply, busy, error } = useApply(ids, onDone);
  const mine = (instances.data ?? []).filter((i) => photo?.event_ids.includes(i.id));
  const onFor = (kindId: number) => mine.filter((i) => i.kind_id === kindId).map((i) => i.id);
  return (
    <div className="t-event">
      {photo && <p className="t-muted">{photo.event_label ? `Now: ${photo.event_label}` : "No event"}</p>}
      <div className="t-chips">
        {kinds.data?.map((k) => (
          <button key={k.id} className={`t-chip t-chip--big ${onFor(k.id).length ? "is-on" : ""}`} disabled={busy}
            aria-pressed={onFor(k.id).length > 0}
            onClick={() => (onFor(k.id).length ? apply({ remove_event_ids: onFor(k.id) }) : apply({ event_kind_id: k.id }))}>
            {k.name}
          </button>
        ))}
        <button
          className="t-chip t-chip--big"
          onClick={async () => {
            const name = window.prompt("New event type (e.g. Family reunion)")?.trim();
            if (!name) return;
            const k = await api.addEventKind(name);
            await qc.invalidateQueries({ queryKey: ["eventKinds"] });
            apply({ event_kind_id: k.id });
          }}
        >
          ＋ New
        </button>
      </div>
      {photo?.event_label && (
        <button className="t-btn t-btn--danger-text" disabled={busy} onClick={() => apply({ clear_event: true })}>
          {mine.length > 1 ? "Clear events" : "Clear event"}
        </button>
      )}
      {error && <p className="t-error">{error}</p>}
    </div>
  );
}
