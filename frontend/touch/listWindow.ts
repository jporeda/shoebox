import { useEffect, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ListParams, type PhotoPage, type PhotoSummary } from "../src/api";
import { PAGE_SIZE } from "../src/hooks";
import { stepPhoto } from "./route";

/** Where the viewer last was in its list, so the Photos tab can land on that photo's page. */
export const lastViewed: { id: number | null; index: number } = { id: null, index: 0 };

/** The photo viewer's place in its list, fetched 20 at a time around where it is (never the whole
 *  list): the photo before and after, "6 of 1921", and stepping. The pages are kept as they were
 *  when the viewer opened (`opened`), so a change made here (dating a photo in "Undated") doesn't
 *  shift the list under you; edits still show, since cached pages are patched in place. */
export function useListWindow(list: ListParams, id: number) {
  const qc = useQueryClient();
  const opened = useRef(Date.now()).current;
  const keyOf = (n: number) => ["photos", list, "viewer", opened, n];
  const [pos, setPos] = useState<{ id: number; index: number } | null>(null);
  // Opening (or jumping to a photo that isn't a step away): ask for the page holding it.
  const found = useQuery({
    queryKey: ["photos", list, "viewer", opened, "around", id],
    queryFn: () => api.photos({ ...list, around: id, limit: PAGE_SIZE }),
    enabled: pos?.id !== id,
    staleTime: Infinity,
  });
  useEffect(() => {
    const d = found.data;
    const n = (d?.offset ?? 0) / PAGE_SIZE;
    if (d && !qc.getQueryData(keyOf(n))) qc.setQueryData(keyOf(n), d);
  }, [found.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const inFound = found.data ? found.data.items.findIndex((p) => p.id === id) : -1;
  const index = pos?.id === id ? pos.index : inFound >= 0 ? (found.data!.offset ?? 0) + inFound : -1;

  const [total, setTotal] = useState<number | null>(null);
  const known = total ?? found.data?.total ?? 0;
  // A subset (a Check group's photos, a person's, a filtered list) goes round: Previous on the
  // first photo is the last, Next on the last is the first. All photos stop at either end.
  const subset = Object.entries(list).some(([k, v]) => v !== undefined && v !== "" && k !== "order");
  const wrap = subset && known > 1;
  const around = (i: number) => (wrap ? (i + known) % known : i);
  const prevIndex = index < 0 ? null : index > 0 ? index - 1 : wrap ? known - 1 : null;
  const nextIndex = index < 0 ? null : index < known - 1 ? index + 1 : wrap ? 0 : null;
  // The pages of this photo and its neighbours, and a few photos further each way, so the next page
  // is there before a swipe reaches it.
  const want = index < 0 ? [] : [...new Set([index, prevIndex, nextIndex, around(index - 4), around(index + 4)]
    .filter((i): i is number => i !== null && i >= 0 && i < known).map((i) => Math.floor(i / PAGE_SIZE)))];
  const pages = useQueries({
    queries: want.map((n) => ({
      queryKey: keyOf(n),
      queryFn: () => api.photos({ ...list, offset: n * PAGE_SIZE, limit: PAGE_SIZE }),
      staleTime: Infinity,
    })),
  });
  const byPage = new Map<number, PhotoPage>();
  want.forEach((n, i) => pages[i].data && byPage.set(n, pages[i].data!));
  const firstTotal = [...byPage.values()][0]?.total;
  useEffect(() => {
    if (total === null && firstTotal !== undefined) setTotal(firstTotal);
  }, [firstTotal, total]);
  const at = (i: number | null): PhotoSummary | null =>
    i === null ? null : byPage.get(Math.floor(i / PAGE_SIZE))?.items[i % PAGE_SIZE] ?? null;

  const current = at(index) ?? (inFound >= 0 ? found.data!.items[inFound] : null);
  const prev = at(prevIndex);
  const next = at(nextIndex);
  useEffect(() => {
    if (index >= 0) Object.assign(lastViewed, { id, index });
  }, [id, index]);
  const step = (to: "prev" | "next") => {
    const i = to === "prev" ? prevIndex : nextIndex;
    const p = to === "prev" ? prev : next;
    if (i === null || !p) return;
    setPos({ id: p.id, index: i });
    stepPhoto(p.id);
  };
  return { current, prev, next, index, total: known, step };
}
