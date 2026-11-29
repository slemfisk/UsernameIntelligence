import "server-only";

/**
 * Stateless dashboard sessions: an HMAC-SHA256-signed cookie (Web Crypto, so it runs the same
 * in proxy.ts and in route handlers). The cookie carries only a random session ID and expiry.
 *
 * CSRF: a synchronizer token derived from the session ID (HMAC with a separate label). It is
 * rendered into the page for the dashboard's own scripts and required on every state-changing
 * request, together with a same-origin check.
 *
 * Revocation: sessions can't be revoked one by one; rotating UI_SESSION_SECRET ends all of them.
 */

export const SESSION_COOKIE_SECURE = "__Host-ui_session"; // __Host-: Secure, Path=/, no Domain
export const SESSION_COOKIE_INSECURE = "ui_session";

export type Session = { sid: string; exp: number };

const encoder = new TextEncoder();
const keys = new Map<string, Promise<CryptoKey>>();

function key(secret: string): Promise<CryptoKey> {
  let k = keys.get(secret);
  if (!k) {
    k = crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [
      "sign",
      "verify",
    ]);
    keys.set(secret, k);
  }
  return k;
}

export function b64url(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let s = "";
  for (const b of arr) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64url(text: string): Uint8Array<ArrayBuffer> | null {
  if (!/^[A-Za-z0-9_-]*$/.test(text)) return null;
  try {
    const bin = atob(text.replace(/-/g, "+").replace(/_/g, "/"));
    const out = new Uint8Array(new ArrayBuffer(bin.length));
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  } catch {
    return null;
  }
}

async function sign(secret: string, data: string): Promise<string> {
  return b64url(await crypto.subtle.sign("HMAC", await key(secret), encoder.encode(data)));
}

export async function createSession(
  secret: string,
  hours: number,
  now = Date.now(),
): Promise<{ value: string; session: Session; maxAge: number }> {
  const sid = b64url(crypto.getRandomValues(new Uint8Array(18)));
  const maxAge = Math.round(hours * 3600);
  const session = { sid, exp: Math.floor(now / 1000) + maxAge };
  const payload = b64url(encoder.encode(JSON.stringify({ v: 1, ...session })));
  return { value: `${payload}.${await sign(secret, `s:${payload}`)}`, session, maxAge };
}

export async function verifySession(
  value: string | undefined,
  secret: string,
  now = Date.now(),
): Promise<Session | null> {
  if (!value || value.length > 512) return null;
  const [payload, signature, extra] = value.split(".");
  if (!payload || !signature || extra !== undefined) return null;
  const sig = fromB64url(signature);
  // canonical encoding only: no alternative spellings of the same signature bytes
  if (!sig || b64url(sig) !== signature) return null;
  // crypto.subtle.verify compares in constant time
  const ok = await crypto.subtle.verify("HMAC", await key(secret), sig, encoder.encode(`s:${payload}`));
  if (!ok) return null;
  const raw = fromB64url(payload);
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(new TextDecoder().decode(raw));
    if (
      typeof parsed === "object" &&
      parsed !== null &&
      "v" in parsed &&
      parsed.v === 1 &&
      "sid" in parsed &&
      typeof parsed.sid === "string" &&
      "exp" in parsed &&
      typeof parsed.exp === "number" &&
      parsed.exp > Math.floor(now / 1000)
    ) {
      return { sid: parsed.sid, exp: parsed.exp };
    }
  } catch {
    return null;
  }
  return null;
}

export async function csrfTokenFor(session: Session, secret: string): Promise<string> {
  return sign(secret, `csrf:${session.sid}`);
}

export async function verifyCsrfToken(
  token: string | null,
  session: Session,
  secret: string,
): Promise<boolean> {
  if (!token || token.length > 128) return false;
  const sig = fromB64url(token);
  if (!sig || b64url(sig) !== token) return false;
  return crypto.subtle.verify("HMAC", await key(secret), sig, encoder.encode(`csrf:${session.sid}`));
}

export function sessionCookieName(insecure: boolean): string {
  return insecure ? SESSION_COOKIE_INSECURE : SESSION_COOKIE_SECURE;
}

export function readCookie(header: string | null, name: string): string | undefined {
  if (!header) return undefined;
  for (const part of header.split(";")) {
    const [k, ...rest] = part.trim().split("=");
    if (k === name) return rest.join("=");
  }
  return undefined;
}
