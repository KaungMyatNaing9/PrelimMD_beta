"use client";
import { useState } from "react";
import { uploadBlank, type BlankReport } from "../lib/api";

// A form learned from a photo reads copies but is not clean enough to print them on. The
// clinic gives the form's empty PDF once; it is checked against the form, then every copy
// is refilled onto it. The caller is told the result, because this control is removed once
// the form no longer needs it.
export default function CleanBlank({ templateId, onDone }: { templateId: string; onDone?: (report: BlankReport) => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  return <span className="clean-blank">
    <label>Upload the empty form (no answers on it) as a PDF{" "}
      <input type="file" accept="application/pdf,.pdf" disabled={busy} onChange={async e => {
        const input = e.currentTarget;
        const file = input.files?.[0];
        if (!file) return;
        setBusy(true);
        setNote("");
        try {
          const report = await uploadBlank(templateId, file);
          setNote(`Saved.${notCarried(report)}`);
          onDone?.(report);
        } catch (err) {
          setNote(err instanceof Error ? err.message : "Could not use that PDF.");
        } finally {
          setBusy(false);
          input.value = "";
        }
      }} />
    </label>
    {busy ? <small>Checking that it is the same form…</small> : note ? <small>{note}</small> : null}
  </span>;
}

// The reviewer-taught answer places that could not be moved onto the new blank, for the message.
export const notCarried = (report: BlankReport) =>
  report.taught_not_carried.length ? ` Not carried over from the photo: ${report.taught_not_carried.join(", ")}.` : "";
