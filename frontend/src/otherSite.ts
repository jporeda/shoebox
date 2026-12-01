/** The other Shoebox app on this Mac: the desktop site (port 8000) or the phone and iPad app (port
 *  8001), at the same name or address this page was opened with. The Vite dev servers pair up the
 *  same way (5173 and 5174). Null when this page isn't on one of those ports (nothing to link to). */
const PAIRS: Record<string, { desktop: string; touch: string }> = {
  "8000": { desktop: "8000", touch: "8001" },
  "8001": { desktop: "8000", touch: "8001" },
  "5173": { desktop: "5173", touch: "5174" },
  "5174": { desktop: "5173", touch: "5174" },
};

/** `photoId`: open that photo there too (the desktop's photo page, or the touch app's viewer). */
export function otherSiteUrl(to: "desktop" | "touch", photoId?: number | null): string | null {
  const pair = PAIRS[location.port];
  if (!pair) return null;
  const hash = photoId ? (to === "desktop" ? `#/photo/${photoId}` : `#/?view=${photoId}`) : "#/";
  return `${location.protocol}//${location.hostname}:${pair[to]}/${hash}`;
}
