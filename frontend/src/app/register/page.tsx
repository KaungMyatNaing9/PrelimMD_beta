"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { listPatients } from "../../lib/api";
import { createAccount } from "../../lib/session";

// A patient makes their own account. It opens the forms the clinic holds under their name, and
// the forms they upload themselves; a patient with nothing on file yet starts empty.
const words = (s: string): string[] => s.toLowerCase().match(/[a-z0-9]+/g) ?? [];
export default function Register() {
  const router = useRouter();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const get = (key: string) => String(form.get(key) ?? "");
    setBusy(true);
    setError("");
    try {
      const asked = words(get("name"));
      if (asked.length < 2) { setError("Enter your full name, first and last."); return; }
      // Every word of the name must be in one patient's name on file, and in only one.
      const { patients } = await listPatients();
      const found = patients.filter(p => p.name && asked.every(w => words(p.name ?? "").includes(w)));
      if (found.length > 1) { setError("More than one patient has that name. Ask the clinic to set up your account."); return; }
      const problem = await createAccount(get("user"), get("password"), get("name"), found[0]?.date_of_birth ?? "");
      if (problem) setError(problem);
      else router.push("/me");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not look that up.");
    } finally {
      setBusy(false);
    }
  };

  return <section className="card">
    <p className="eyebrow">PrelimMD · patient portal</p>
    <h1>Create an account</h1>
    <p>Your account shows the forms your clinic holds under your name, and lets you upload your
      own.</p>
    <form className="signin" onSubmit={submit}>
      <label>Full name<input name="name" autoComplete="name" required /></label>
      <label>User name<input name="user" autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false} required /></label>
      <label>Password<input name="password" type="password" autoComplete="off" required /></label>
      <button disabled={busy}>{busy ? "Checking…" : "Create account"}</button>
      {error ? <p role="alert" className="error">{error}</p> : null}
    </form>
    <p className="warn">Demo accounts, not security: an account is kept in this browser only, and
      the server behind it is open.</p>
    <p><Link href="/">Back to sign in</Link></p>
  </section>;
}
