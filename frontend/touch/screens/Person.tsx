import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ApiError, type Person } from "../../src/api";
import { birthdayLabel, daysIn, monthName, usePeople, useTwinPairs, useTwins } from "../../src/peopleData";
import { FamilySection } from "../family";
import { backOr } from "../route";
import { plural, Sheet } from "../ui";
import { Photos } from "./Photos";

/** One person: "‹ People", their name, and their photos oldest first. Under the People tab. */
export function PersonScreen({ id }: { id: number }) {
  const people = usePeople();
  const { twinsOf } = useTwins();
  const person = people.data?.find((p) => p.id === id);
  const back = () => backOr("#/people?tab=everyone");
  const [details, setDetails] = useState(false);
  return (
    <div className="t-person-page">
      <div className="t-subhead">
        <button className="t-btn t-btn--plain t-subhead__back" onClick={back} aria-label="Back to People">
          ‹<span className="t-subhead__word"> People</span>
        </button>
        <span className="t-subhead__title">{person?.name ?? "…"}</span>
        {person && (
          <button className="t-btn t-btn--plain t-subhead__edit" onClick={() => setDetails(true)}
            aria-label={`${person.name}: birthday, maiden name and family`}>
            Details
          </button>
        )}
        {person && (
          <span className="t-muted t-small t-subhead__count">
            {/* A phone has room for one line: just "· 471". */}
            <span className="t-subhead__short">· {person.photo_count ?? person.face_count}</span>
            <span className="t-subhead__long">
              {plural(person.photo_count ?? person.face_count, "photo")}
              {twinsOf(id).length > 0 && ` · twin of ${twinsOf(id).map((t) => t.name).join(", ")}`}
            </span>
          </span>
        )}
      </div>
      <Photos list={{ person_id: id, order: "chrono" }} bare />
      {person && (
        <Sheet open={details} onClose={() => setDetails(false)} title={person.name} full>
          <PersonDetails person={person} />
          <FamilySection person={person} onOpen={() => setDetails(false)} />
        </Sheet>
      )}
    </div>
  );
}

/** A person's birthday (month, day, year: any of them) and maiden name, each saved as it's set. */
function PersonDetails({ person }: { person: Person }) {
  const qc = useQueryClient();
  const [error, setError] = useState("");
  const [year, setYear] = useState(person.birth_year ? String(person.birth_year) : "");
  const [maiden, setMaiden] = useState(person.maiden_name ?? "");
  const save = async (body: Parameters<typeof api.updatePerson>[1]) => {
    setError("");
    try {
      await api.updatePerson(person.id, body);
      qc.invalidateQueries({ queryKey: ["people"] });
      qc.invalidateQueries({ queryKey: ["edits"] });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const saveYear = () => {
    const v = year.trim() ? Number(year) : null;
    if (v === (person.birth_year ?? null)) return;
    if (v !== null && !(Number.isInteger(v) && v >= 1850 && v <= 2100)) return setError("A year like 1952");
    save({ birth_year: v });
  };
  const saveMaiden = () => {
    const v = maiden.trim() || null;
    if (v !== (person.maiden_name ?? null)) save({ maiden_name: v });
  };
  const m = person.birth_month;
  const known = birthdayLabel(person);
  return (
    <div className="t-persondetails">
      <div className="t-field">
        <span className="t-field__label">Birthday{known && <span className="t-muted"> · {known}</span>}</span>
        <div className="t-persondetails__birthday">
          <select aria-label="Month" value={m ?? ""}
            onChange={(e) => {
              const month = e.target.value ? Number(e.target.value) : null;
              // A day past the new month's end (Jan 31 → Feb) drops to its last day.
              save({ birth_month: month, birth_day: month && person.birth_day ? Math.min(person.birth_day, daysIn(month, person.birth_year)) : null });
            }}>
            <option value="">Month</option>
            {Array.from({ length: 12 }, (_, i) => <option key={i} value={i + 1}>{monthName(i + 1)}</option>)}
          </select>
          <select aria-label="Day" value={person.birth_day ?? ""} disabled={!m}
            onChange={(e) => save({ birth_day: e.target.value ? Number(e.target.value) : null })}>
            <option value="">Day</option>
            {m && Array.from({ length: daysIn(m, person.birth_year) }, (_, i) => <option key={i} value={i + 1}>{i + 1}</option>)}
          </select>
          <input aria-label="Year" inputMode="numeric" pattern="[0-9]*" maxLength={4} placeholder="Year" value={year}
            onChange={(e) => setYear(e.target.value.replace(/\D/g, ""))} onBlur={saveYear}
            onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLInputElement).blur()} />
        </div>
        {person.kind !== "pet" && <span className="t-muted t-small">The year dates photos from their age.</span>}
      </div>
      {person.kind !== "pet" && (
        <label className="t-field">
          <span className="t-field__label">Maiden name</span>
          <input value={maiden} onChange={(e) => setMaiden(e.target.value)} onBlur={saveMaiden}
            onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLInputElement).blur()}
            placeholder="Last name at birth, e.g. Jones" autoCapitalize="words" autoCorrect="off" spellCheck={false} enterKeyHint="done" />
        </label>
      )}
      {error && <p className="t-error">{error}</p>}
    </div>
  );
}


/** Twins as one, "Ana or Ben": the photos with a face that's one of them, not known which. Each
 *  twin's own page has only the faces confirmed as them. */
export function TwinsScreen({ a, b }: { a: number; b: number }) {
  const pairs = useTwinPairs();
  const pair = pairs.data?.find((t) => t.person_id === a && t.alt_person_id === b);
  const back = () => backOr("#/people?tab=everyone");
  return (
    <div className="t-person-page">
      <div className="t-subhead">
        <button className="t-btn t-btn--plain t-subhead__back" onClick={back} aria-label="Back to People">
          ‹<span className="t-subhead__word"> People</span>
        </button>
        <span className="t-subhead__title">{pair?.name ?? "…"}</span>
        {pair && (
          <span className="t-muted t-small t-subhead__count">
            <span className="t-subhead__short">· {pair.photo_count}</span>
            <span className="t-subhead__long">{plural(pair.photo_count, "photo")} · not sure which twin</span>
          </span>
        )}
      </div>
      <Photos list={{ pair: `${a},${b}`, order: "chrono" }} bare />
    </div>
  );
}
