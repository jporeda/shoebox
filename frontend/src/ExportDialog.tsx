import { useRef, useState } from "react";
import { api, type ExportSelection } from "./api";
import "./ExportDialog.css";

type Phase = "ready" | "planning" | "writing" | "done" | "error";

/** Chrome, Edge and Arc can write into a folder the person picks; Safari can't, so it gets a zip. */
type PickingWindow = Window & {
  showDirectoryPicker?: (options: { mode: "readwrite"; id: string }) => Promise<FileSystemDirectoryHandle>;
};
const picking = typeof window !== "undefined" ? (window as PickingWindow) : null;
const canPickFolder = !!picking?.showDirectoryPicker;

async function exists(dir: FileSystemDirectoryHandle, name: string): Promise<boolean> {
  try {
    await dir.getFileHandle(name);
    return true;
  } catch {
    return false;
  }
}

/** The name to save under: "1985-06-01.jpg", or "1985-06-01 (2).jpg" when that name is taken. Nothing is overwritten. */
async function freeName(dir: FileSystemDirectoryHandle, name: string): Promise<string> {
  const dot = name.lastIndexOf(".");
  const stem = dot > 0 ? name.slice(0, dot) : name;
  const ext = dot > 0 ? name.slice(dot) : "";
  let candidate = name;
  for (let n = 2; await exists(dir, candidate); n++) candidate = `${stem} (${n})${ext}`;
  return candidate;
}

/** Save one copy at its path under the chosen folder ("1985/1985-06-01_0000_….jpg"), making folders as needed. */
async function saveCopy(root: FileSystemDirectoryHandle, path: string, blob: Blob): Promise<string> {
  const parts = path.split("/");
  const file = parts.pop() ?? path;
  let dir = root;
  for (const folder of parts) dir = await dir.getDirectoryHandle(folder, { create: true });
  const name = await freeName(dir, file);
  const handle = await dir.getFileHandle(name, { create: true });
  const out = await handle.createWritable();
  await out.write(blob);
  await out.close();
  return name;
}

export function ExportDialog({ photoIds, onClose }: { photoIds: number[]; onClose: () => void }) {
  const [phase, setPhase] = useState<Phase>("ready");
  const [progress, setProgress] = useState({ done: 0, total: 0 });
  const [plan, setPlan] = useState<ExportSelection | null>(null);
  const [failed, setFailed] = useState<string[]>([]);
  const [saved, setSaved] = useState(0);
  const [folder, setFolder] = useState("");
  const [error, setError] = useState("");
  const stop = useRef(false);

  const busy = phase === "planning" || phase === "writing";

  /** Folder export: the copies are fetched one at a time and saved as they arrive. */
  async function exportToFolder() {
    stop.current = false;
    let root: FileSystemDirectoryHandle;
    try {
      root = await picking!.showDirectoryPicker!({ mode: "readwrite", id: "shoebox-export" });
    } catch {
      return; // the picker was cancelled
    }
    setFolder(root.name);
    setPhase("planning");
    setFailed([]);
    setSaved(0);
    try {
      const p = await api.exportSelection(photoIds);
      setPlan(p);
      setProgress({ done: 0, total: p.files.length });
      setPhase("writing");
      let written = 0;
      const problems: string[] = [];
      for (const f of p.files) {
        if (stop.current) break;
        try {
          const res = await fetch(api.exportCopyUrl(p.token, f.photo_id));
          if (!res.ok) throw new Error(res.status === 404 ? "the export expired; start it again" : `HTTP ${res.status}`);
          await saveCopy(root, f.path, await res.blob());
          written++;
        } catch (e) {
          problems.push(`${f.path}: ${e instanceof Error ? e.message : String(e)}`);
        }
        setSaved(written);
        setProgress((g) => ({ done: g.done + 1, total: g.total }));
      }
      setFailed(problems);
      setPhase("done");
    } catch (e) {
      setError(String(e));
      setPhase("error");
    }
  }

  /** Safari: the server builds one zip of every copy, which the browser saves. */
  async function exportAsZip() {
    setPhase("planning");
    setError("");
    try {
      const p = await api.exportSelection(photoIds);
      setPlan(p);
      const a = document.createElement("a");
      a.href = api.exportZipUrl(p.token);
      a.download = "shoebox-export.zip";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setSaved(p.files.length);
      setPhase("done");
    } catch (e) {
      setError(String(e));
      setPhase("error");
    }
  }

  const skipped = plan?.skipped ?? [];

  return (
    <div className="xdialog-scrim" onClick={() => !busy && onClose()}>
      <div className="xdialog" role="dialog" aria-modal="true" aria-label="Export photos" onClick={(e) => e.stopPropagation()}>
        <h2>Export {photoIds.length} photo{photoIds.length === 1 ? "" : "s"}</h2>
        <p className="muted">
          Copies carry the dates, places, names and captions Shoebox has for each photo. The originals are not changed.
        </p>

        {phase === "ready" && (
          <>
            {canPickFolder ? (
              <button className="btn btn--primary" onClick={exportToFolder}>Choose a folder…</button>
            ) : (
              <>
                <p className="muted">This browser can't write into a folder you choose, so the copies come as one zip file.</p>
                <button className="btn btn--primary" onClick={exportAsZip}>Download zip</button>
              </>
            )}
          </>
        )}

        {phase === "planning" && <p>Preparing the copies…</p>}

        {phase === "writing" && (
          <>
            <p>Saving to <strong>{folder}</strong>: {progress.done} of {progress.total}</p>
            <progress value={progress.done} max={Math.max(progress.total, 1)} />
            <div className="xdialog__actions">
              <button className="btn btn--ghost" onClick={() => (stop.current = true)}>Stop</button>
            </div>
          </>
        )}

        {phase === "done" && (
          <>
            <p>
              {canPickFolder ? <>Saved {saved} copies to <strong>{folder}</strong>.</> : <>Zip download started with {saved} copies.</>}
            </p>
            {skipped.length > 0 && (
              <details>
                <summary>{skipped.length} left out</summary>
                <ul>{skipped.map((s) => <li key={s.photo_id}>Photo {s.photo_id}: {s.reason}</li>)}</ul>
              </details>
            )}
            {failed.length > 0 && (
              <details open>
                <summary>{failed.length} could not be saved</summary>
                <ul>{failed.map((f) => <li key={f}>{f}</li>)}</ul>
              </details>
            )}
            <div className="xdialog__actions">
              <button className="btn btn--primary" onClick={onClose}>Done</button>
            </div>
          </>
        )}

        {phase === "error" && (
          <>
            <div className="error">{error}</div>
            <div className="xdialog__actions">
              <button className="btn btn--ghost" onClick={onClose}>Close</button>
            </div>
          </>
        )}

        {phase === "ready" && (
          <div className="xdialog__actions">
            <button className="btn btn--ghost" onClick={onClose}>Cancel</button>
          </div>
        )}
      </div>
    </div>
  );
}
