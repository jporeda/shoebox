import { useRef, useState } from "react";
import { api, type ExportSelection } from "./api";
import { canPickFolder, downloadZip, pickFolder, saveAllToFolder } from "./exportCopies";
import "./ExportDialog.css";

type Phase = "ready" | "planning" | "writing" | "done" | "error";

/** The desktop grid's Export: copies of the selected photos into a folder (or one zip, in Safari). */
export function ExportDialog({ photoIds, onClose }: { photoIds: number[]; onClose: () => void }) {
  const [phase, setPhase] = useState<Phase>("ready");
  const [done, setDone] = useState(0);
  const [plan, setPlan] = useState<ExportSelection | null>(null);
  const [failed, setFailed] = useState<string[]>([]);
  const [saved, setSaved] = useState(0);
  const [folder, setFolder] = useState("");
  const [error, setError] = useState("");
  const stop = useRef(false);

  const busy = phase === "planning" || phase === "writing";

  async function exportToFolder() {
    stop.current = false;
    const root = await pickFolder();
    if (!root) return;
    setFolder(root.name);
    setPhase("planning");
    try {
      const p = await api.exportSelection(photoIds);
      setPlan(p);
      setDone(0);
      setPhase("writing");
      const result = await saveAllToFolder(root, p, setDone, () => stop.current);
      setSaved(result.written);
      setFailed(result.failed);
      setPhase("done");
    } catch (e) {
      setError(String(e));
      setPhase("error");
    }
  }

  async function exportAsZip() {
    setPhase("planning");
    try {
      const p = await api.exportSelection(photoIds);
      setPlan(p);
      downloadZip(p.token);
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

        {phase === "ready" &&
          (canPickFolder ? (
            <button className="btn btn--primary" onClick={exportToFolder}>Choose a folder…</button>
          ) : (
            <>
              <p className="muted">This browser can't write into a folder you choose, so the copies come as one zip file.</p>
              <button className="btn btn--primary" onClick={exportAsZip}>Download zip</button>
            </>
          ))}

        {phase === "planning" && <p>Preparing the copies…</p>}

        {phase === "writing" && plan && (
          <>
            <p>Saving to <strong>{folder}</strong>: {done} of {plan.files.length}</p>
            <progress value={done} max={Math.max(plan.files.length, 1)} />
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
                <ul>{skipped.map((s) => <li key={s.photo_id}>{s.name || `Photo ${s.photo_id}`}: {s.reason}</li>)}</ul>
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
