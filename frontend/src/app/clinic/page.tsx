"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { listPatients, type Patient } from "../../lib/api";

// The clinic's view: every patient the store can name, most recent first.
export default function Clinic() {
  const [data, setData] = useState<{ patients: Patient[]; unidentified_forms: number }>();
  const [error, setError] = useState("");
  useEffect(() => {
    listPatients().then(setData).catch(e => setError(e instanceof Error ? e.message : "Could not load patients"));
  }, []);
  const unnamed = data?.unidentified_forms ?? 0;

  return <section className="card wide">
    <p className="eyebrow">Clinic portal</p>
    <h1>Patients</h1>
    <p><Link href="/capture">Capture a form</Link> · <Link href="/forms">All stored forms</Link></p>
    {error ? <p role="alert" className="error">{error}</p> : !data ? <p>Loading…</p> : <>
      {data.patients.length === 0
        ? <p><small>No patients yet. A form is filed under a patient once its name and date of birth are read.</small></p>
        : <table className="stored">
            <thead><tr><th>Name</th><th>Date of birth</th><th>Forms</th><th>Latest form</th><th /></tr></thead>
            <tbody>{data.patients.map(p => <tr key={p.patient_key}>
              <td>{p.name ?? <small>unnamed</small>}</td>
              <td>{p.date_of_birth}</td>
              <td>{p.forms}</td>
              <td>{new Date(p.last_seen).toLocaleString()}</td>
              <td><Link href={`/patients/${encodeURIComponent(p.patient_key)}`}>Open</Link></td>
            </tr>)}</tbody>
          </table>}
      {unnamed ? <p><small>{unnamed} stored {unnamed === 1 ? "form has" : "forms have"} no name and date
        of birth read, so {unnamed === 1 ? "it is" : "they are"} not filed under a patient yet (a blank form,
        for one). See <Link href="/forms">All stored forms</Link>.</small></p> : null}
    </>}
  </section>;
}
