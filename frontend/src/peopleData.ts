import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ApiError, pairLabel, type Person, type Relation } from "./api";

/** People data shared by the desktop and touch apps (no components here). */
export const usePeople = () => useQuery({ queryKey: ["people"], queryFn: api.people });

/** Each pair of twins as one entry, "Ana or Ben", with the photos where it isn't known which. */
export const useTwinPairs = () => useQuery({ queryKey: ["twinPairs"], queryFn: api.twinPairs });

/** "A or B": a face that's one of two people, not known which (twins). */
export type Pair = { person_id: number; alt_person_id: number };

/** Known twins: people someone has paired on a "one of two" face. twinsOf(id) lists them, and
 *  pairs are each such pair once, "Ana or Ben" (never also "Ben or Ana"), for the name box. */
export function useTwins() {
  const people = usePeople();
  const byId = new Map((people.data ?? []).map((p) => [p.id, p]));
  const twinsOf = (id: number | null | undefined): Person[] =>
    id == null ? [] : (byId.get(id)?.twin_ids ?? []).flatMap((t) => byId.get(t) ?? []);
  const pairs = (people.data ?? []).flatMap((p) =>
    twinsOf(p.id)
      .map((t) => ({ label: pairLabel(p.name, t.name), pair: { person_id: p.id, alt_person_id: t.id } }))
      .filter((x) => x.label.startsWith(`${p.name} or `)), // each pair once, from its first name
  );
  return { twinsOf, pairs };
}

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export const monthName = (m: number) => MONTH_NAMES[m - 1];

/** Mary Smith, maiden name Jones → "Mary Jones": the name with the last name they were born with. */
export function maidenForm(p: { name: string; maiden_name?: string | null }): string {
  if (!p.maiden_name) return p.name;
  const words = p.name.trim().split(/\s+/);
  return [...(words.length > 1 ? words.slice(0, -1) : words), p.maiden_name].join(" ");
}

/** "June 3, 1952", "June 3", "1952", or "" when nothing is known. */
export function birthdayLabel(p: { birth_year?: number | null; birth_month?: number | null; birth_day?: number | null }): string {
  const md = p.birth_month ? `${monthName(p.birth_month)}${p.birth_day ? ` ${p.birth_day}` : ""}` : "";
  return [md, p.birth_year ?? ""].filter(Boolean).join(md && p.birth_year ? ", " : "");
}

/** Days in a month (February: 29 unless the year is known not to be a leap year). */
export const daysIn = (month: number, year?: number | null) => new Date(year ?? 2000, month, 0).getDate();

/** The relations a person can set, in the order the picker lists them. */
export const RELATIONS: { value: Relation; label: string }[] = [
  { value: "parent", label: "Parent" },
  { value: "child", label: "Child" },
  { value: "spouse", label: "Spouse" },
  { value: "sibling", label: "Sibling" },
  { value: "half_sibling", label: "Half-sibling" },
  { value: "grandparent", label: "Grandparent" },
  { value: "grandchild", label: "Grandchild" },
  { value: "great_grandparent", label: "Great-grandparent" },
  { value: "great_grandchild", label: "Great-grandchild" },
  { value: "aunt_uncle", label: "Aunt or uncle" },
  { value: "niece_nephew", label: "Niece or nephew" },
  { value: "cousin", label: "First cousin" },
  { value: "parent_in_law", label: "Parent-in-law" },
  { value: "child_in_law", label: "Child-in-law" },
  { value: "sibling_in_law", label: "Sibling-in-law" },
];
export const relationLabel = (r: string) => RELATIONS.find((x) => x.value === r)?.label ?? r;

/** A person's family (what was set, either way round, and what follows from it), and the actions:
 *  add someone (an existing person, or a new name), remove a set relationship, confirm a worked-out
 *  one (which sets it, so it stays whatever happens to what it came from). */
export function useFamily(personId: number) {
  const qc = useQueryClient();
  const family = useQuery({ queryKey: ["family", personId], queryFn: () => api.family(personId) });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      qc.invalidateQueries({ queryKey: ["family"] }); // everyone's: it reads both ways
      qc.invalidateQueries({ queryKey: ["people"] });
      qc.invalidateQueries({ queryKey: ["edits"] });
      return true;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
      return false;
    } finally {
      setBusy(false);
    }
  };
  return {
    relatives: family.data?.relatives ?? [],
    loading: family.isLoading,
    busy,
    error,
    add: (relation: Relation, who: { other_id: number } | { name: string }) => run(() => api.addRelative(personId, { relation, ...who })),
    confirm: (otherId: number, relation: Relation) => run(() => api.addRelative(personId, { relation, other_id: otherId })),
    remove: (relationshipId: number) => run(() => api.removeRelationship(relationshipId)),
  };
}
