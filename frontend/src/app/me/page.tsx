"use client";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { analyze, deleteAnalysis, deriveTemplate, findPatient, getAnalysis, markSubmittedBy, type PatientRecord } from "../../lib/api";
import { currentAccount, currentSession, deleteCreatedAccount, isCreatedAccount } from "../../lib/session";
import PatientForms, { ExportRecord, StandardRecord } from "../../components/PatientForms";

// A patient's own view: the forms they filled in, what the clinic holds from them, and a way to
// upload a form themselves. A patient with nothing on file yet sees an empty page and the upload.
export default function MyForms() {
  // undefined while loading, null when no form is on file yet
  const [record, setRecord] = useState<PatientRecord | null>();
  const [error, setError] = useState("");
  const router = useRouter();
  const s = currentSession();
  const name = s?.role === "patient" ? s.name : "";
  const dob = s?.role === "patient" ? s.dob : "";
  const load = () => {
    if (!name) return; // the portal sends anyone else to sign-in
    findPatient(name, dob, currentAccount()).then(setRecord).catch(e => {
      const message = e instanceof Error ? e.message : "";
      if (message.startsWith("No forms are stored")) setRecord(null);
      else setError(message || "Could not load your forms");
    });
  };
  useEffect(load, []); // eslint-disable-line react-hooks/exhaustive-deps

  return <section className="card wide">
    <p className="eyebrow">Patient portal</p>
    {error ? <p role="alert" className="error">{error}</p> : record === undefined ? <p>Loading…</p> : <>
      <h1>{record?.name ?? name}</h1>
      <Upload name={name} dob={dob} onDone={load} />
      {record ? <>
        <p>The answers your clinic holds from the forms you filled in. Confirm the ones that are
          right, and edit any that are wrong. The old value stays on record.</p>
        <p><ExportRecord record={record} /></p>
        <StandardRecord rows={record.standard ?? []} />
        <PatientForms forms={record.forms} staff={false} by={`patient: ${record.name ?? name}`} onSaved={load} />
      </> : <p>No forms on file yet. Upload one above, or the clinic will add the ones you fill in there.</p>}
      {isCreatedAccount() ? <p><button className="quiet" onClick={async () => {
        if (!window.confirm("Delete your account and the forms you uploaded? Forms the clinic scanned stay with the clinic.")) return;
        // The forms this account uploaded go with it; the clinic's own forms stay.
        const mine = currentAccount();
        for (const f of record?.forms ?? []) {
          const a = await getAnalysis(f.analysis_id).catch(() => null);
          if (a?.submitted_by?.account === mine) await deleteAnalysis(f.analysis_id).catch(() => {});
        }
        const problem = deleteCreatedAccount();
        if (problem) setError(problem); else router.replace("/");
      }}>Delete my account</button></p> : null}
    </>}
  </section>;
}

// A patient sends a form themselves: read like any upload, then filed under them.
function Upload({ name, dob, onDone }: { name: string; dob: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [withModel, setWithModel] = useState(false);
  return <section className="record">
    <header><strong>Upload a form</strong></header>
    <p><small>A photo or PDF of a form you filled in.</small></p>
    <label><input type="checkbox" checked={withModel} disabled={busy} onChange={e => setWithModel(e.target.checked)} /> Use Qwen2.5-VL 7B</label>
    <input type="file" accept="image/*,.pdf,.heic" disabled={busy} onChange={async e => {
      const input = e.currentTarget;
      const file = input.files?.[0];
      if (!file) return;
      setBusy(true);
      setNote("");
      try {
        const read = await analyze(file, withModel);
        // A form no learned form matches is learned from this copy, so it can be refilled at
        // once and later copies of it match. A page with nothing to learn is still stored.
        if (!read.matched_known_template) {
          try { await deriveTemplate(read.analysis_id, false, file.name.replace(/\.[^.]+$/, "")); } catch {}
        }
        // A form that names someone else, or another birth date, is not this patient's: it is
        // left for the clinic rather than merged into their record.
        const other = notThisPatient(read, name, dob);
        if (other) {
          setNote(`This form looks like it belongs to ${other}, not you, so it was not added to your record. If it is yours, ask the clinic.`);
          return;
        }
        await markSubmittedBy(read.analysis_id, name, dob, currentAccount());
        setNote("Read and stored. It is listed below.");
        onDone();
      } catch (err) {
        setNote(err instanceof Error ? err.message : "Could not upload that file.");
      } finally {
        setBusy(false);
        input.value = "";
      }
    }} />
    {busy ? <p>{withModel ? "Reading your form with OCR and Qwen2.5-VL…" : "Reading your form…"}</p> : null}
    {note ? <p><small>{note}</small></p> : null}
  </section>;
}

// Who a form says it is about, when that is clearly not the signed-in patient: a name read off it
// sharing no word with theirs, or a birth date on a different day. Nothing read is no objection.
function notThisPatient(read: any, name: string, dob: string): string | null {
  const value = (key: string) => {
    const f = (read.detected_fields ?? []).find((x: any) => x.canonical_key === key && x.normalized_value);
    return f ? String(f.normalized_value) : "";
  };
  const words = (s: string): string[] => s.toLowerCase().match(/[a-z]{2,}/g) ?? [];
  const readName = value("patient.full_name") || [value("patient.first_name"), value("patient.last_name")].filter(Boolean).join(" ");
  const readBirth = value("patient.date_of_birth");
  const mine = words(name);
  // A name OCR garbled ("\4y / \QG@%2" off a handwritten line) is no name, so it is no objection.
  // A clean one is, whether one word or several: "Nakagawa" alone is someone else's surname.
  const garbled = /[^\p{L}\s'.,-]/u.test(readName);
  const theirs = words(readName);
  const otherName = !garbled && theirs.length > 0 && mine.length > 0 && !theirs.some(w => mine.includes(w));
  const day = (s: string) => {
    const m = s.match(/^\s*(\d{4})\D(\d{1,2})\D(\d{1,2})/) ?? s.match(/^\s*(\d{1,2})\D(\d{1,2})\D(\d{4})/);
    if (!m) return "";
    return m[1].length === 4 ? `${+m[1]}-${+m[2]}-${+m[3]}` : `${+m[3]}-${+m[1]}-${+m[2]}`;
  };
  const otherBirth = dob && readBirth && day(dob) && day(readBirth) && day(dob) !== day(readBirth);
  if (!otherName && !otherBirth) return null;
  return [readName || "someone else", readBirth ? `born ${readBirth}` : ""].filter(Boolean).join(", ");
}
