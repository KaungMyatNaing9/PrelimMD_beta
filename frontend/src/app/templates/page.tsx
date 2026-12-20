"use client";
import { useEffect, useState } from "react";
import CleanBlank, { notCarried } from "../../components/CleanBlank";
import { deleteTemplate, listTemplates, templateImageUrl, type LearnedTemplate } from "../../lib/api";

// Every form the system has learned. A form is learned once, from its blank, and every later
// copy is read through it and can be refilled onto it. The list grows as forms are learned.
export default function Templates() {
  const [rows, setRows] = useState<LearnedTemplate[]>();
  const [error, setError] = useState("");
  // What the last blank upload did, kept here because its form's upload control goes with it.
  const [notice, setNotice] = useState("");
  useEffect(() => {
    listTemplates().then(setRows).catch(e => setError(e instanceof Error ? e.message : "Could not load learned forms"));
  }, []);

  return <section className="card wide">
    <p className="eyebrow">Clinic portal</p>
    <h1>Learned forms</h1>
    <p>A clinic uses a handful of forms thousands of times, so each is learned once, from its blank.
      Every later copy is read through what was learned, and can be refilled onto it.</p>
    {notice ? <p role="status"><small>{notice}</small></p> : null}
    {error ? <p role="alert" className="error">{error}</p>
      : !rows ? <p>Loading…</p>
      : rows.length === 0 ? <p><small>No forms learned yet. Upload a blank form under Capture, tick
          &quot;This is a blank form&quot;, and press &quot;Learn template from this form&quot;.</small></p>
      : <div className="templates">{rows.map(t => <div className="template" key={t.template_id}>
          {/* Versioned by when it was learned, so a replaced master is not shown from the cache. */}
          <a href={`${templateImageUrl(t.template_id)}?v=${encodeURIComponent(t.learned_at ?? "")}`} target="_blank" rel="noreferrer">
            <img src={`${templateImageUrl(t.template_id)}?v=${encodeURIComponent(t.learned_at ?? "")}`} alt={`First page of ${shownName(t)}, blank`} />
          </a>
          <strong>{shownName(t)}</strong>
          <small>{t.template_id} · {t.page_count} {t.page_count === 1 ? "page" : "pages"} · {t.field_count} answer regions
            {t.taught_count ? ` · ${t.taught_count} taught by a reviewer` : ""}</small>
          <small>Learned from {t.from_blank ? "a blank form" : "a filled copy"}
            {t.master_source === "image" ? " (a photo)" : t.master_source === "pdf" ? " (a PDF)" : ""}
            {t.learned_at ? ` · ${new Date(t.learned_at).toLocaleString()}` : ""}</small>
          <small>{t.copies_read} {t.copies_read === 1 ? "copy" : "copies"} read through it</small>
          {/* A photo reads copies but is not clean enough to print them on. */}
          {t.master_source === "image" ? <>
            <small className="warn">Copies are not printed on a photo. Upload this form&apos;s empty PDF to print clean copies.</small>
            <CleanBlank templateId={t.template_id} onDone={report => {
              setNotice(`${shownName(t)} now prints on its clean blank.${notCarried(report)}`);
              listTemplates().then(setRows).catch(() => {});
            }} />
          </> : null}
          <button className="quiet" onClick={async () => {
            if (!window.confirm(`Delete the learned form “${shownName(t)}”? New uploads will no longer match it.`)) return;
            try { await deleteTemplate(t.template_id); setRows(await listTemplates()); }
            catch (e) { setError(e instanceof Error ? e.message : "Could not delete"); }
          }}>Delete</button>
        </div>)}</div>}
  </section>;
}

// A form learned without a name was called after its upload's id, which means nothing to a reader.
const shownName = (t: LearnedTemplate) => (t.template_name.startsWith("Derived from") ? `Form ${t.template_id}` : t.template_name);
