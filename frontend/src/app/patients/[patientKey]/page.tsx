"use client";
import Link from "next/link";
import { use, useEffect, useState } from "react";
import { patientHistory, type PatientRecord } from "../../../lib/api";
import PatientForms, { ExportRecord, StandardRecord } from "../../../components/PatientForms";

// One patient as the clinic sees them: every form held, with its answers.
export default function Patient({ params }: { params: Promise<{ patientKey: string }> }) {
  const { patientKey } = use(params);
  const [record, setRecord] = useState<PatientRecord>();
  const [error, setError] = useState("");
  const load = () => patientHistory(decodeURIComponent(patientKey)).then(setRecord)
    .catch(e => setError(e instanceof Error ? e.message : "Could not load this patient"));
  useEffect(() => { load(); }, [patientKey]); // eslint-disable-line react-hooks/exhaustive-deps

  return <section className="card wide">
    <p className="eyebrow"><Link href="/clinic">Patients</Link> · clinic portal</p>
    {error ? <p role="alert" className="error">{error}</p> : !record ? <p>Loading…</p> : <>
      <h1>{record.name ?? "Unnamed patient"}</h1>
      <p>Born {record.date_of_birth} · {record.forms.length} {record.forms.length === 1 ? "form" : "forms"} stored</p>
      <p><ExportRecord record={record} /></p>
      <StandardRecord rows={record.standard ?? []} />
      <PatientForms forms={record.forms} staff by="clinic staff" onSaved={load} />
    </>}
  </section>;
}
