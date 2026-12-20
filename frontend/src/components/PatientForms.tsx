"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { chooseOption, confirmField, correctAnalysis, deriveTemplate, getAnalysis, imageUrl, listChoices, NeedsCleanBlank, regenerate, saveJson, type ChoiceQuestion, type PatientForm, type PatientRecord, type StandardRow } from "../lib/api";
import CleanBlank, { notCarried } from "./CleanBlank";

// One patient's stored forms, newest first: each as it was scanned, with the answers read off
// it, and a clean copy refilled onto the form's learned blank. Clinic and patient see the same
// record; only staff get the way into review.
// `by` names the editor in the correction history: "clinic staff", or the patient. `onSaved`
// lets the page reload what it shows from all forms (the merged record) after a change.
export default function PatientForms({ forms, staff, by, onSaved }: { forms: PatientForm[]; staff: boolean; by: string; onSaved?: () => void }) {
  return <>{forms.map(f => <StoredForm key={f.analysis_id} form={f} staff={staff} by={by} onSaved={onSaved} />)}</>;
}

function StoredForm({ form, staff, by, onSaved }: { form: PatientForm; staff: boolean; by: string; onSaved?: () => void }) {
  // undefined while loading, null if it could not be loaded
  const [analysis, setAnalysis] = useState<any>();
  const [making, setMaking] = useState(false);
  const [note, setNote] = useState("");
  const [learning, setLearning] = useState(false);
  const [formName, setFormName] = useState("");
  // The learned form a refused copy needs a clean blank PDF for, until staff give it.
  const [needsBlank, setNeedsBlank] = useState<string | null>(null);
  // The learned form's options for each tick-box question, so an unanswered one can be ticked here.
  const [choices, setChoices] = useState<ChoiceQuestion[]>([]);
  useEffect(() => {
    getAnalysis(form.analysis_id).then(setAnalysis).catch(() => setAnalysis(null));
    listChoices(form.analysis_id).then(setChoices).catch(() => setChoices([]));
  }, [form.analysis_id]);
  const answers = (analysis?.detected_fields ?? []).filter(answered).sort(inReadingOrder);
  // Questions the form asks that have no answer on file: written blank, or not read. Tick boxes
  // and signatures are marks on paper, not something to type.
  // A question the form asks again (the name at the top of every page) is not a blank once
  // it is answered anywhere on the form, and is listed once.
  // Where one question appears twice, the tick-box version wins: it can be answered by ticking.
  const questionId = (f: any) => f.canonical_key ?? caption(f.label_text).toLowerCase();
  const answeredIds = new Set(answers.map(questionId));
  const isChoice = (f: any) => choices.some(c => c.field_id === f.field_id);
  const kept = new Map<string, any>();
  for (const f of [...(analysis?.detected_fields ?? [])].sort(inReadingOrder)) {
    if (answered(f) || MARKS.includes(f.field_type) || caption(f.label_text) === "(no caption)") continue;
    const id = questionId(f);
    if (answeredIds.has(id)) continue;
    if (!kept.has(id) || (!isChoice(kept.get(id)) && isChoice(f))) kept.set(id, f);
  }
  const blanks = [...kept.values()].sort(inReadingOrder);
  // A staff edit is the review; a patient's edit stays flagged until someone confirms it.
  const saveTo = (f: any) => async (value: string) => {
    await correctAnalysis(form.analysis_id, f.field_id, value, by, staff);
    setAnalysis(await getAnalysis(form.analysis_id));
    onSaved?.();
  };

  // A form no learned form matched is learned from this copy; its answers are lifted off the
  // page to make the master. Every later copy of the form is then read through it.
  const learn = async () => {
    setLearning(true);
    setNote("");
    try {
      const learned = await deriveTemplate(form.analysis_id, false, formName);
      setAnalysis(await getAnalysis(form.analysis_id));
      setNote(learned.linked
        ? "This is a form already learned from its PDF, so it was filed under that form."
        : "Learned. Later copies of this form are read through it.");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "Could not learn this form.");
    } finally {
      setLearning(false);
    }
  };

  // Same as the review page: fetched, so the server can say which values had nowhere to go.
  const refill = async () => {
    setMaking(true);
    setNote("");
    setNeedsBlank(null);
    try {
      const copy = await regenerate(form.analysis_id);
      // Opened first: a browser allows a new tab only shortly after the click.
      const url = URL.createObjectURL(copy.blob);
      window.open(url, "_blank");
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      setAnalysis(await getAnalysis(form.analysis_id)); // learned by the refill, if it was not
      setNote([
        copy.unplaced.length ? `Not on the copy, no slot for: ${copy.unplaced.join(", ")}.` : "Every value found a slot.",
        copy.aligned === "no" ? "The photo could not be lined up with the blank, so check where the values landed." : "",
      ].join(" ").trim());
    } catch (e) {
      // Learned from a photo: staff can give the blank PDF here; a patient is told who will.
      if (e instanceof NeedsCleanBlank) {
        getAnalysis(form.analysis_id).then(setAnalysis).catch(() => {});
        setNeedsBlank(e.templateId);
        setNote(staff ? e.message : "A clean copy needs this form's blank PDF, which the clinic adds. Please try again later.");
      } else {
        setNote(e instanceof Error ? e.message : "Could not make the copy.");
      }
    } finally {
      setMaking(false);
    }
  };

  return <section className="record">
    <header>
      <strong>Form read {new Date(form.stored_at).toLocaleString()}</strong>
      {form.signed_off
        ? <span className="badge">Reviewed</span>
        : <span className="badge low">Not yet reviewed</span>}
    </header>
    {form.changed_since_previous.length ? <ul className="changes">
      {form.changed_since_previous.map(c => <li key={c.key}>
        Changed since the form before: {readable(c.key)} <code>{String(c.was)}</code> → <code>{String(c.now)}</code>
      </li>)}
    </ul> : null}
    {analysis === undefined ? <p>Loading…</p>
      : analysis === null ? <p className="error">This form could not be loaded.</p>
      : <>
        {/* The form as it came in: every page, opened full size on a click. */}
        <div className="scans">{(analysis.pages ?? []).map((p: any, i: number) => {
          const src = imageUrl(p.image_url ?? `/api/v1/form-analyses/${form.analysis_id}/pages/${i}/image`);
          return <a key={i} href={src} target="_blank" rel="noreferrer"><img src={src} alt={`Page ${i + 1} as scanned`} /></a>;
        })}</div>
        <table className="stored"><tbody>{answers.map((f: any) =>
          <Answer key={f.field_id} field={f} staff={staff} save={saveTo(f)}
            editable={staff || !IDENTITY.includes(f.canonical_key)}
            confirm={async () => {
              await confirmField(form.analysis_id, f.field_id, by);
              setAnalysis(await getAnalysis(form.analysis_id));
              onSaved?.();
            }} />)}</tbody></table>
        {blanks.length ? <details className="blanks">
          <summary>{blanks.length} {blanks.length === 1 ? "question" : "questions"} with no answer on file: fill them in</summary>
          <table className="stored"><tbody>{blanks.map((f: any) => {
            const choice = choices.find(c => c.field_id === f.field_id);
            return choice
              ? <Choose key={f.field_id} field={f} options={choice.options} choose={async option => {
                  await chooseOption(form.analysis_id, f.field_id, option, by, staff);
                  setAnalysis(await getAnalysis(form.analysis_id));
                  onSaved?.();
                }} />
              : <Blank key={f.field_id} field={f} save={saveTo(f)} />;
          })}</tbody></table>
        </details> : null}
        <p className="toolbar">
          {/* Always offered: a form not learned yet is learned from this copy when it is refilled. */}
          <button disabled={making} onClick={refill}>{making ? "Making the copy…" : staff ? "Regenerate filled PDF" : "Get a clean filled copy"}</button>
          {analysis.matched_known_template ? null : <>
            <input aria-label="Form name" placeholder="Form name (optional)" value={formName}
              disabled={learning} onChange={e => setFormName(e.target.value)} />
            <button className="quiet" disabled={learning} onClick={learn}>{learning ? "Learning…" : "Learn this form"}</button>
          </>}
          <button className="quiet" onClick={() => saveJson(`form-${form.analysis_id}.json`, formExport(form, analysis))}>Download JSON</button>
          {analysis.matched_known_template || note
            ? <small>{analysis.matched_known_template && !needsBlank ? `Refilled onto the learned blank, form ${analysis.matched_known_template}.` : ""}{note ? ` ${note}` : ""}</small>
            : null}
        </p>
        {needsBlank && staff ? <p><CleanBlank templateId={needsBlank} onDone={report => {
          setNeedsBlank(null);
          setNote(`The clean blank is saved.${notCarried(report)} Press "Regenerate filled PDF" again for the copy.`);
        }} /></p> : null}
      </>}
    {staff ? <p><Link href={`/review/${form.analysis_id}`}>Open in review</Link></p> : null}
  </section>;
}

// One answer, editable in place. Saving files the old value in the form's history.
function Answer({ field, staff, save, editable, confirm }: { field: any; staff: boolean; save: (value: string) => Promise<void>; editable: boolean; confirm: () => Promise<void> }) {
  const shown = field.normalized_value === true ? "Yes" : String(field.normalized_value);
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState("");
  const commit = async () => {
    try { await save(draft ?? ""); setDraft(null); setError(""); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not save."); }
  };
  return <tr>
    <th>{caption(field.label_text)}</th>
    <td>{draft === null ? <>
        {shown}
        {field.needs_review ? <span className="badge low">needs review</span> : null}
        {/* Staff or the patient confirm a flagged answer in one press; editing stays for a wrong one. */}
        {field.needs_review ? <button className="edit confirm" title="Confirm this answer as read"
          onClick={async () => { try { await confirm(); setError(""); } catch (e) { setError(e instanceof Error ? e.message : "Could not confirm."); } }}>✓ Confirm</button> : null}
        {editable ? <button className="edit" onClick={() => setDraft(shown)}>Edit</button> : null}
      </> : <>
        <input value={draft} autoFocus onChange={e => setDraft(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter") commit(); if (e.key === "Escape") setDraft(null); }} />
        <button className="edit" onClick={commit}>Save</button>
        <button className="edit quiet" onClick={() => setDraft(null)}>Cancel</button>
      </>}
      {error ? <small className="error">{error}</small> : null}</td>
  </tr>;
}

// The patient as one standard record: one row per standard question, merged from every form
// on file, whatever each form called it. A second value read for the same question is shown
// beside the first, for a person to settle.
export function StandardRecord({ rows }: { rows: StandardRow[] }) {
  if (!rows.length) return null;
  return <section className="record standard">
    <header>
      <strong>Patient record</strong>
      <small>One answer per standard question, merged from every form on file</small>
    </header>
    <table className="stored"><tbody>{rows.map(r => <tr key={r.key}>
      <th>{r.label}</th>
      <td>{r.value}{r.also.length ? <span className="badge low">also read: {r.also.join(", ")}</span> : null}</td>
    </tr>)}</tbody></table>
  </section>;
}

// An unanswered tick-box question: one button per option the form prints. Choosing one ticks
// that option's box, which is where the regenerated copy then draws its X.
function Choose({ field, options, choose }: { field: any; options: string[]; choose: (option: number) => Promise<void> }) {
  const [error, setError] = useState("");
  return <tr>
    <th>{caption(field.label_text)}</th>
    <td>
      {options.map((o, i) => <button key={i} className="edit quiet" onClick={async () => {
        try { await choose(i); setError(""); }
        catch (e) { setError(e instanceof Error ? e.message : "Could not save."); }
      }}>☐ {o}</button>)}
      {error ? <small className="error">{error}</small> : null}
    </td>
  </tr>;
}

// A question with no answer yet: type one and save it. It then moves up among the answers.
function Blank({ field, save }: { field: any; save: (value: string) => Promise<void> }) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const commit = async () => {
    if (!draft.trim()) return;
    try { await save(draft.trim()); setError(""); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not save."); }
  };
  return <tr>
    <th>{caption(field.label_text)}</th>
    <td>
      <input value={draft} placeholder="Not filled in" onChange={e => setDraft(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter") commit(); }} />
      <button className="edit" disabled={!draft.trim()} onClick={commit}>Save</button>
      {error ? <small className="error">{error}</small> : null}
    </td>
  </tr>;
}

// One form as exported: its answers in reading order, each under the form's own question and
// its standard key, with how sure the reader was and whether a person still has to check it.
function formExport(form: PatientForm, a: any) {
  return {
    analysis_id: a.analysis_id,
    read_at: form.stored_at,
    learned_form: a.matched_known_template,
    signed_off: form.signed_off,
    answers: (a.detected_fields ?? []).filter(answered).sort(inReadingOrder).map((f: any) => ({
      question: caption(f.label_text),
      standard_key: f.canonical_key,
      value: f.normalized_value,
      page: (f.page_index ?? 0) + 1,
      confidence: f.confidence,
      needs_review: f.needs_review,
      source: f.source,
    })),
  };
}

// The whole patient as one file: the standard record, then every form it was merged from.
export function ExportRecord({ record }: { record: PatientRecord }) {
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      const analyses = await Promise.all(record.forms.map(f => getAnalysis(f.analysis_id)));
      saveJson(`${(record.name ?? "patient").replace(/\W+/g, "-").toLowerCase()}-record.json`, {
        patient: { name: record.name, date_of_birth: record.date_of_birth },
        record: record.standard,
        forms: record.forms.map((f, i) => formExport(f, analyses[i])),
      });
    } finally {
      setBusy(false);
    }
  };
  return <button className="quiet" disabled={busy} onClick={save}>{busy ? "Preparing…" : "Download patient record (JSON)"}</button>;
}

const MARKS = ["checkbox", "signature_presence"];
// What a patient's sign-in finds them by. Changing these is the clinic's job.
const IDENTITY = ["patient.full_name", "patient.first_name", "patient.middle_name", "patient.last_name", "patient.date_of_birth"];
// A caption as printed can carry the form's own answer line ("_____ Employer Phone Number").
const caption = (label: string) => label.replace(/[_\u2024\u2025\u2026.]{2,}/g, " ").replace(/\s+/g, " ").trim() || "(no caption)";
const answered = (f: any) =>
  f.normalized_value !== null && f.normalized_value !== undefined && f.normalized_value !== "" && f.normalized_value !== false;
// Page by page, then top to bottom and left to right: the order the form was filled in.
const inReadingOrder = (a: any, b: any) =>
  ((a.page_index ?? 0) - (b.page_index ?? 0)) || (a.answer_bbox.y - b.answer_bbox.y) || (a.answer_bbox.x - b.answer_bbox.x);
// "patient.home_phone" -> "home phone"
const readable = (key: string) => (key.split(".").pop() ?? key).replaceAll("_", " ");
