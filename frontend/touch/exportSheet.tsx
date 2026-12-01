import { useEffect, useRef, useState } from "react";
import { api, type ExportSelection } from "../src/api";
import { canPickFolder, canShareFiles, downloadZip, fetchCopyFile, pickFolder, saveAllToFolder } from "../src/exportCopies";
import { plural, Sheet } from "./ui";

/** Photos handed to the share sheet at once: about 40 MB of scans, comfortable on an iPhone or iPad. */
export const SHARE_BATCH = 50;

type Step =
  | { at: "start" }
  | { at: "planning" }
  | { at: "fetching"; batch: number; done: number } // getting one batch's copies
  | { at: "ready"; batch: number; files: File[] } // waiting for the Save tap (the share sheet needs a tap)
  | { at: "folder"; done: number } // saving into a chosen folder
  | { at: "finished"; note: string }
  | { at: "error"; message: string };

/** Export: copies of the photos showing on the Photos tab, with their dates, places, names and captions.
 *  On iPad and iPhone the share sheet saves them: "Save to Files" asks where, "Save Images" puts them in
 *  Photos. It opens only straight after a tap, so each batch is got ready first, then saved with a tap. */
export function ExportSheet({ open, onClose, photoIds, what }: {
  open: boolean;
  onClose: () => void;
  photoIds: number[];
  /** What's being exported, for the title: "this page", "all 342 photos". */
  what: string;
}) {
  const [step, setStep] = useState<Step>({ at: "start" });
  const [plan, setPlan] = useState<ExportSelection | null>(null);
  const [failed, setFailed] = useState<string[]>([]);
  const stop = useRef(false);
  const idsKey = photoIds.join(",");

  // A new set of photos (another page, another filter) starts over.
  useEffect(() => {
    stop.current = true;
    setStep({ at: "start" });
    setPlan(null);
    setFailed([]);
  }, [idsKey, open]);

  const batches = plan ? Math.ceil(plan.files.length / SHARE_BATCH) : 0;
  const range = (b: number) => {
    const from = b * SHARE_BATCH + 1;
    const to = Math.min((b + 1) * SHARE_BATCH, plan?.files.length ?? 0);
    return batches > 1 ? `photos ${from}–${to}` : plural(to, "photo");
  };

  async function start(): Promise<ExportSelection | null> {
    stop.current = false;
    setStep({ at: "planning" });
    try {
      const p = await api.exportSelection(photoIds);
      setPlan(p);
      if (!p.files.length) setStep({ at: "finished", note: "None of these photos can be exported." });
      return p.files.length ? p : null;
    } catch (e) {
      setStep({ at: "error", message: String(e) });
      return null;
    }
  }

  async function fetchBatch(p: ExportSelection, b: number) {
    const part = p.files.slice(b * SHARE_BATCH, (b + 1) * SHARE_BATCH);
    const files: File[] = [];
    setStep({ at: "fetching", batch: b, done: 0 });
    for (const f of part) {
      if (stop.current) return;
      try {
        files.push(await fetchCopyFile(p.token, f.photo_id, f.path));
      } catch (e) {
        setFailed((was) => [...was, `${f.path}: ${e instanceof Error ? e.message : String(e)}`]);
      }
      setStep({ at: "fetching", batch: b, done: files.length });
    }
    setStep({ at: "ready", batch: b, files });
  }

  async function share(b: number, files: File[]) {
    try {
      await navigator.share({ files });
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return; // closed the share sheet: try again
      setStep({ at: "error", message: String(e) });
      return;
    }
    if (b + 1 < batches && plan) void fetchBatch(plan, b + 1);
    else setStep({ at: "finished", note: `Shared ${plan ? plural(plan.files.length - failed.length, "photo") : ""}.` });
  }

  async function toFolder() {
    const root = await pickFolder();
    if (!root) return;
    const p = await start();
    if (!p) return;
    setStep({ at: "folder", done: 0 });
    const r = await saveAllToFolder(root, p, (done) => setStep({ at: "folder", done }), () => stop.current);
    setFailed(r.failed);
    setStep({ at: "finished", note: `Saved ${plural(r.written, "photo")} to ${root.name}.` });
  }

  async function asZip() {
    const p = await start();
    if (!p) return;
    downloadZip(p.token);
    setStep({ at: "finished", note: `Downloading one zip file with ${plural(p.files.length, "photo")}.` });
  }

  const busy = step.at === "planning" || step.at === "fetching" || step.at === "folder";
  const close = () => {
    stop.current = true;
    onClose();
  };

  return (
    <Sheet open={open} onClose={close} title={`Export ${what}`}>
      <p className="t-muted">
        Copies with the dates, places, names and captions from Shoebox. The photos here don't change.
      </p>

      {step.at === "start" && (
        <>
          {canPickFolder ? (
            <button className="t-btn t-btn--primary t-btn--big" onClick={toFolder}>Choose where to save…</button>
          ) : canShareFiles ? (
            <>
              <button className="t-btn t-btn--primary t-btn--big" onClick={async () => { const p = await start(); if (p) void fetchBatch(p, 0); }}>
                Get {plural(photoIds.length, "photo")} ready
              </button>
              <p className="t-muted t-small">
                Then tap Save: choose <strong>Save to Files</strong> to pick a folder, or <strong>Save Images</strong> to add them to Photos.
                {photoIds.length > SHARE_BATCH && ` They're saved ${SHARE_BATCH} at a time.`}
              </p>
            </>
          ) : null}
          {!canPickFolder && (
            <button className={`t-btn t-btn--block ${canShareFiles ? "" : "t-btn--primary"}`} onClick={asZip}>
              Download one zip file
            </button>
          )}
        </>
      )}

      {step.at === "planning" && <p role="status">Checking the photos…</p>}

      {step.at === "fetching" && (
        <div role="status">
          <p>Getting {range(step.batch)} ready: {step.done} of {Math.min(SHARE_BATCH, (plan?.files.length ?? 0) - step.batch * SHARE_BATCH)}</p>
          <progress className="t-progress" value={step.done} max={SHARE_BATCH} />
        </div>
      )}

      {step.at === "ready" && (
        <>
          <button className="t-btn t-btn--primary t-btn--big" onClick={() => share(step.batch, step.files)}>
            Save {range(step.batch)}…
          </button>
          {batches > 1 && <p className="t-muted t-small">Part {step.batch + 1} of {batches}.</p>}
        </>
      )}

      {step.at === "folder" && plan && (
        <div role="status">
          <p>Saving {step.done} of {plan.files.length}</p>
          <progress className="t-progress" value={step.done} max={plan.files.length} />
        </div>
      )}

      {step.at === "finished" && <p role="status">{step.note}</p>}
      {step.at === "error" && <p className="t-error" role="alert">{step.message}</p>}

      {(plan?.skipped.length ?? 0) > 0 && (
        <details className="t-small">
          <summary>{plural(plan!.skipped.length, "photo")} left out</summary>
          <ul>{plan!.skipped.map((s) => <li key={s.photo_id}>{s.name || `Photo ${s.photo_id}`}: {s.reason}</li>)}</ul>
        </details>
      )}
      {failed.length > 0 && (
        <details className="t-small" open>
          <summary>{plural(failed.length, "photo")} couldn't be copied</summary>
          <ul>{failed.map((f) => <li key={f}>{f}</li>)}</ul>
        </details>
      )}
      {busy && (
        <button className="t-btn t-btn--block" onClick={() => (stop.current = true, setStep({ at: "start" }))}>
          Stop
        </button>
      )}
    </Sheet>
  );
}
