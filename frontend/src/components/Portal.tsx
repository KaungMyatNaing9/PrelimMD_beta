"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { currentSession, endSession, homeOf } from "../lib/session";

// Pages only clinic staff see, and the page only a signed-in patient sees. The sign-in page
// at "/" is open to everyone.
const CLINIC_PAGES = ["/clinic", "/patients", "/capture", "/forms", "/review", "/templates"];
const PATIENT_PAGES = ["/me"];

// Wraps every page and says who is signed in. Signed out, a gated page leads to sign-in;
// signed in, the sign-in page and the other role's pages lead home. A gate for the demo,
// not security.
export default function Portal({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  // The browser's storage does not exist on the server, so nothing renders until mounted.
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  const session = mounted ? currentSession() : null;

  const needs = CLINIC_PAGES.some(p => path.startsWith(p)) ? "clinic"
    : PATIENT_PAGES.some(p => path.startsWith(p)) ? "patient" : null;
  const allowed = session ? path !== "/" && (needs === null || needs === session.role) : needs === null;
  const target = session ? homeOf(session) : "/";
  useEffect(() => { if (mounted && !allowed) router.replace(target); }, [mounted, allowed, target, router]);

  if (!mounted || !allowed) return null;
  const signOut = () => { endSession(); router.replace("/"); };
  return <>
    {session ? <nav className="portal">
      <strong>PrelimMD</strong>
      {session.role === "clinic" ? <>
        <Link href="/clinic">Patients</Link>
        <Link href="/forms">Stored forms</Link>
        <Link href="/templates">Learned forms</Link>
        <Link href="/capture">Capture</Link>
        <span>Clinic staff</span>
      </> : <>
        <Link href="/me">My forms</Link>
        <span>{session.name}</span>
      </>}
      <button onClick={signOut}>Sign out</button>
    </nav> : null}
    {children}
  </>;
}
