/** Saving export copies in the browser, shared by the desktop Export dialog and the touch app's
 *  Export sheet. The server plans the copies (api.exportSelection) and builds each one on request;
 *  where they end up depends on what the browser can do:
 *  - a folder the person picks (Chrome, Edge, Arc on a computer): canPickFolder, saveAllToFolder;
 *  - the share sheet (Safari on iPad and iPhone, Android): canShareFiles. Its "Save to Files" asks
 *    where to put them, and "Save Images" adds them to Photos;
 *  - otherwise one zip file, downloaded: downloadZip. */
import { api, type ExportSelection } from "./api";

type PickingWindow = Window & {
  showDirectoryPicker?: (options: { mode: "readwrite"; id: string }) => Promise<FileSystemDirectoryHandle>;
};
const picking = typeof window !== "undefined" ? (window as PickingWindow) : null;

export const canPickFolder = !!picking?.showDirectoryPicker;

export const canShareFiles = (() => {
  try {
    return (
      typeof navigator !== "undefined" &&
      typeof navigator.canShare === "function" &&
      navigator.canShare({ files: [new File([""], "photo.jpg", { type: "image/jpeg" })] })
    );
  } catch {
    return false;
  }
})();

/** The folder picker; null when it was cancelled. */
export async function pickFolder(): Promise<FileSystemDirectoryHandle | null> {
  try {
    return await picking!.showDirectoryPicker!({ mode: "readwrite", id: "shoebox-export" });
  } catch {
    return null;
  }
}

/** "1985/1985-06-01_0000_Album_IMG-1.jpg" → "1985-06-01_0000_Album_IMG-1.jpg" */
export const fileName = (path: string) => path.split("/").pop() ?? path;

/** One copy, built by the server from the plan the token stands for. */
export async function fetchCopy(token: string, photoId: number): Promise<Blob> {
  const res = await fetch(api.exportCopyUrl(token, photoId));
  if (!res.ok) throw new Error(res.status === 404 ? "the export expired; start it again" : `HTTP ${res.status}`);
  return res.blob();
}

/** A copy as a file for the share sheet. */
export async function fetchCopyFile(token: string, photoId: number, path: string): Promise<File> {
  const blob = await fetchCopy(token, photoId);
  return new File([blob], fileName(path), { type: blob.type || "image/jpeg" });
}

async function exists(dir: FileSystemDirectoryHandle, name: string): Promise<boolean> {
  try {
    await dir.getFileHandle(name);
    return true;
  } catch {
    return false;
  }
}

/** The name to save under: "x.jpg", or "x (2).jpg" when that name is taken. Nothing is overwritten. */
async function freeName(dir: FileSystemDirectoryHandle, name: string): Promise<string> {
  const dot = name.lastIndexOf(".");
  const stem = dot > 0 ? name.slice(0, dot) : name;
  const ext = dot > 0 ? name.slice(dot) : "";
  let candidate = name;
  for (let n = 2; await exists(dir, candidate); n++) candidate = `${stem} (${n})${ext}`;
  return candidate;
}

/** Save one copy at its path under the chosen folder ("1985/…jpg"), making folders as needed. */
async function saveCopy(root: FileSystemDirectoryHandle, path: string, blob: Blob): Promise<void> {
  const parts = path.split("/");
  const file = parts.pop() ?? path;
  let dir = root;
  for (const folder of parts) dir = await dir.getDirectoryHandle(folder, { create: true });
  const handle = await dir.getFileHandle(await freeName(dir, file), { create: true });
  const out = await handle.createWritable();
  await out.write(blob);
  await out.close();
}

/** Every planned copy into the folder, one at a time; stops early when `stopped()` says so. */
export async function saveAllToFolder(
  root: FileSystemDirectoryHandle,
  plan: ExportSelection,
  onProgress: (done: number) => void,
  stopped: () => boolean,
): Promise<{ written: number; failed: string[] }> {
  let written = 0;
  const failed: string[] = [];
  for (const [i, f] of plan.files.entries()) {
    if (stopped()) break;
    try {
      await saveCopy(root, f.path, await fetchCopy(plan.token, f.photo_id));
      written++;
    } catch (e) {
      failed.push(`${fileName(f.path)}: ${e instanceof Error ? e.message : String(e)}`);
    }
    onProgress(i + 1);
  }
  return { written, failed };
}

/** The server builds one zip of every copy; the browser downloads it. */
export function downloadZip(token: string) {
  const a = document.createElement("a");
  a.href = api.exportZipUrl(token);
  a.download = "shoebox-export.zip";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
