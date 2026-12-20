// The demo sign-in, remembered in this browser tab only. It decides which pages are shown and
// protects nothing: the API behind them is open. Real accounts are a next step.
export type Session = { role: "clinic" } | { role: "patient"; name: string; dob: string };

// The demo accounts, all with one password. A patient account opens the stored forms of the
// person with this name and date of birth, as read off their form. The three patients are
// invented ones from the benchmark (data/real-forms/LARGE), loaded as described in docs/DEMO.md.
export const PASSWORD = "1234";
const ACCOUNTS = new Map<string, Session>([
  ["admin", { role: "clinic" }],
  ["patient1", { role: "patient", name: "Anselm O Lindqvist", dob: "08/01/1946" }],
  ["patient2", { role: "patient", name: "Lachlan M Eguchi", dob: "11/12/1981" }],
  ["patient3", { role: "patient", name: "Ezekiel S Brightwater", dob: "06/18/1998" }],
]);

// Only the account name is stored, and looked up again on every read, so a value saved by an
// earlier build (or anything else) counts as signed out. Per tab, so one tab can be the clinic
// and another a patient.
const KEY = "prelimmd.account";
// Also kept in memory, for a browser that refuses storage (some privacy settings do). The
// sign-in then lasts until the page is reloaded, instead of bouncing back to sign-in.
let remembered: string | null = null;

// Patient accounts made on the Create account page, kept in this browser for every tab. The
// password is kept as a SHA-256 digest, not as typed.
const CREATED = "prelimmd.created";
// `id` is new with each account, so a user name deleted and taken again starts empty.
type Created = { name: string; dob: string; digest: string; id?: string };

function createdAccounts(): Map<string, Created> {
  try { return new Map(Object.entries(JSON.parse(localStorage.getItem(CREATED) ?? "{}"))); }
  catch { return new Map(); }
}

async function digest(password: string) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(password.trim()));
  return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
}

function lookup(account: string): Session | null {
  const own = createdAccounts().get(account);
  return ACCOUNTS.get(account) ?? (own ? { role: "patient", name: own.name, dob: own.dob } : null);
}

function remember(account: string) {
  remembered = account;
  try { sessionStorage.setItem(KEY, account); } catch {}
}

// "Admin" and " admin " are admin: browsers capitalise and pad what is typed.
export async function signIn(user: string, password: string): Promise<Session | null> {
  const account = user.trim().toLowerCase();
  const own = createdAccounts().get(account);
  const ok = ACCOUNTS.has(account) ? password.trim() === PASSWORD
    : own ? (await digest(password)) === own.digest : false;
  if (!ok) return null;
  remember(account);
  return lookup(account);
}

// A new patient account, linked to forms on file by name and date of birth (the page checks
// that first). Returns what is wrong, or null once the account exists and is signed in.
export async function createAccount(user: string, password: string, name: string, dob: string) {
  const account = user.trim().toLowerCase();
  if (!/^[a-z0-9._-]{3,}$/.test(account)) return "Choose a user name of at least three letters or digits.";
  if (lookup(account)) return "That user name is taken.";
  if (password.trim().length < 4) return "Choose a password of at least four characters.";
  const all = Object.fromEntries(createdAccounts());
  all[account] = { name: name.trim(), dob: dob.trim(), digest: await digest(password), id: crypto.randomUUID() };
  try { localStorage.setItem(CREATED, JSON.stringify(all)); }
  catch { return "This browser refuses to keep an account."; }
  remember(account);
  return null;
}

export function currentSession(): Session | null {
  let account = remembered;
  try { account = sessionStorage.getItem(KEY) ?? account; } catch {} // storage blocked: memory
  return account ? lookup(account) : null;
}

// The account signed in on this tab, if it is one made on the Create account page.
function signedInAccount(): string | null {
  let account = remembered;
  try { account = sessionStorage.getItem(KEY) ?? account; } catch {}
  return account;
}

// Who a patient's uploads are filed under: the built-in user name, or for an account made here
// its user name and its own id, so a later account with the same user name owns none of them.
export const currentAccount = (): string => {
  const account = signedInAccount() ?? "";
  const id = createdAccounts().get(account)?.id;
  return id ? `${account}:${id}` : account;
};

export function isCreatedAccount(): boolean {
  const account = signedInAccount();
  return !!account && !ACCOUNTS.has(account) && createdAccounts().has(account);
}

// Deletes the signed-in account if it was made here, and signs out. The patient's forms stay
// with the clinic. Returns what is wrong, or null once it is gone.
export function deleteCreatedAccount(): string | null {
  const account = signedInAccount();
  if (!account || !isCreatedAccount()) return "The demo’s built-in accounts cannot be deleted.";
  const all = Object.fromEntries(createdAccounts());
  delete all[account];
  try { localStorage.setItem(CREATED, JSON.stringify(all)); }
  catch { return "This browser refuses to change its accounts."; }
  endSession();
  return null;
}

export function endSession() {
  remembered = null;
  try { sessionStorage.removeItem(KEY); } catch {}
}

// Where each role lands after signing in.
export const homeOf = (session: Session) => (session.role === "clinic" ? "/clinic" : "/me");
