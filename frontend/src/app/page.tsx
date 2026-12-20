"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { homeOf, signIn } from "../lib/session";

// The demo sign-in. One form for clinic staff and patients: the account decides which portal
// opens. Someone already signed in never sees it: the portal sends them home.
export default function SignIn() {
  const router = useRouter();
  const [error, setError] = useState("");

  const submit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const session = await signIn(String(form.get("user") ?? ""), String(form.get("password") ?? ""));
    if (session) router.push(homeOf(session));
    else setError("That user name and password are not one of the demo accounts below.");
  };

  return <section className="card">
    <p className="eyebrow">PrelimMD · synthetic-data prototype</p>
    <h1>Sign in</h1>
    <form className="signin" onSubmit={submit}>
      {/* Auto-capitalisation off, so "Admin" cannot spoil the demo account; "current-password"
          so Safari never fills in a generated one. */}
      <label>User name<input name="user" autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false} required /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
      <button>Sign in</button>
      {error ? <p role="alert" className="error">{error}</p> : null}
    </form>
    <p>New patient? <Link href="/register">Create an account</Link></p>
    <p className="warn">Demo sign-in, not security. Accounts: <code>admin</code> for clinic staff,
      and <code>patient1</code>, <code>patient2</code>, <code>patient3</code> for three patients on
      file. The password for all four is <code>1234</code>. The server behind them is open, and real
      accounts are a next step.</p>
  </section>;
}
