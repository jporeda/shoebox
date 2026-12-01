import { useEffect, useState } from "react";
import type { ListParams } from "./api";

export type Route =
  | { view: "grid"; list: ListParams }
  | { view: "photo"; id: number; list: ListParams }
  | { view: "jobs" }
  | { view: "settings" }
  | { view: "places" }
  | { view: "people"; tab: "name" | "check" | "people" }
  | { view: "person"; id: number }
  | { view: "backs"; kind: "loose" | "paired"; album_id?: number; undated: boolean };

export function parseHash(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#/, "").split("?");
  const q = new URLSearchParams(query);
  const list: ListParams = {
    album_id: q.get("album") ? Number(q.get("album")) : undefined,
    person_id: q.get("person") ? Number(q.get("person")) : undefined,
    status: (q.get("status") as ListParams["status"]) || undefined,
    duplicates: q.get("dups") === "1" || undefined,
    order: (q.get("order") as ListParams["order"]) || "album",
    ids: q.get("ids") || undefined,
    albums: q.get("albums") || undefined,
    years: q.get("years") || undefined,
    people: q.get("people") || undefined,
    people_mode: q.get("pmode") === "any" ? "any" : undefined,
    events: q.get("events") || undefined,
  };
  const m = path.match(/^\/photo\/(\d+)/);
  if (m) return { view: "photo", id: Number(m[1]), list };
  if (path.startsWith("/jobs")) return { view: "jobs" };
  if (path.startsWith("/settings")) return { view: "settings" };
  if (path.startsWith("/places")) return { view: "places" };
  const pm = path.match(/^\/people\/(\d+)/);
  if (pm) return { view: "person", id: Number(pm[1]) };
  if (path.startsWith("/people")) {
    const tab = q.get("tab");
    return { view: "people", tab: tab === "people" ? "people" : tab === "check" ? "check" : "name" };
  }
  if (path.startsWith("/backs"))
    return {
      view: "backs",
      kind: q.get("kind") === "paired" ? "paired" : "loose",
      album_id: list.album_id,
      undated: q.get("undated") === "1",
    };
  return { view: "grid", list };
}

export function listQuery(list: ListParams): string {
  const q = new URLSearchParams();
  if (list.album_id !== undefined) q.set("album", String(list.album_id));
  if (list.person_id !== undefined) q.set("person", String(list.person_id));
  if (list.status) q.set("status", list.status);
  if (list.duplicates) q.set("dups", "1");
  if (list.order && list.order !== "album") q.set("order", list.order);
  if (list.ids) q.set("ids", list.ids);
  if (list.albums) q.set("albums", list.albums);
  if (list.years) q.set("years", list.years);
  if (list.people) q.set("people", list.people);
  if (list.people && list.people_mode === "any") q.set("pmode", "any");
  if (list.events) q.set("events", list.events);
  const s = q.toString();
  return s ? `?${s}` : "";
}

export const backsHref = (album_id?: number, undated = false, kind: "loose" | "paired" = "loose") => {
  const q = new URLSearchParams();
  if (kind === "paired") q.set("kind", "paired");
  if (album_id !== undefined) q.set("album", String(album_id));
  if (undated) q.set("undated", "1");
  const s = q.toString();
  return `#/backs${s ? `?${s}` : ""}`;
};
export const gridHref = (list: ListParams) => `#/${listQuery(list)}`;
export const photoHref = (id: number, list: ListParams) => `#/photo/${id}${listQuery(list)}`;

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseHash(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

export const navigate = (href: string) => {
  window.location.hash = href.replace(/^#/, "");
};

/** Like `navigate`, but replaces the current history entry instead of adding one (stepping
 *  between photos), so Back leaves the photo view instead of walking back through every photo. */
export const navigateReplace = (href: string) => {
  const hash = `#${href.replace(/^#/, "")}`;
  if (hash === window.location.hash) return;
  const oldURL = window.location.href;
  history.replaceState(history.state, "", hash);
  // replaceState doesn't fire hashchange; useRoute (and the drawer) listen for it.
  window.dispatchEvent(new HashChangeEvent("hashchange", { oldURL, newURL: window.location.href }));
};

// The photo last opened, and the list it was opened from, so the grid can scroll back to it.
let lastPhoto: { listKey: string; id: number } | null = null;
export const rememberPhoto = (list: ListParams, id: number) => {
  lastPhoto = { listKey: listQuery(list), id };
};
/** The id of the photo last viewed from this list (once; later calls return null). */
export const takeLastPhoto = (list: ListParams): number | null => {
  const p = lastPhoto;
  if (!p || p.listKey !== listQuery(list)) return null;
  lastPhoto = null;
  return p.id;
};
