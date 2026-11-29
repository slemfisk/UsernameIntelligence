import "server-only";

import { cookies } from "next/headers";

import { messageFor } from "@/lib/errors";
import { auditThrottled } from "@/lib/server/audit";
import { serverConfig } from "@/lib/server/config";
import { clientAddress } from "@/lib/server/request-context";
import {
  csrfTokenFor,
  readCookie,
  type Session,
  sessionCookieName,
  verifyCsrfToken,
  verifySession,
} from "@/lib/server/session";
import { sessionStore } from "@/lib/server/session-store";
import { BffError } from "@/lib/server/upstream";

/**
 * Identity model: the dashboard has ONE operator (one password) and talks to FastAPI as ONE
 * API principal (one token). A dashboard session proves "the operator signed in"; FastAPI only
 * ever sees the dashboard's principal, so every session sees the same jobs. This is not
 * per-user identity.
 */

export const CSRF_HEADER = "x-csrf-token";

function cookieName(): string {
  return sessionCookieName(serverConfig().UI_INSECURE_COOKIES === "true");
}

/** A signed cookie is necessary but not sufficient: the session must also still be alive in the
 * server-side registry (not logged out, revoked, idle or from before a restart). */
async function liveSession(value: string | undefined): Promise<Session | null> {
  const config = serverConfig();
  const session = await verifySession(value, config.UI_SESSION_SECRET);
  if (!session) return null;
  return sessionStore.touch(session.sid, config.UI_SESSION_IDLE_MINUTES * 60_000) ? session : null;
}

export async function sessionFromRequest(request: Request): Promise<Session | null> {
  return liveSession(readCookie(request.headers.get("cookie"), cookieName()));
}

/** Route handlers: every BFF route re-checks the session (proxy.ts is only a first filter). */
export async function requireSession(request: Request): Promise<Session> {
  const session = await sessionFromRequest(request);
  if (!session) throw new BffError(401, "unauthorized", messageFor("unauthorized"));
  return session;
}

const LOOPBACK = /^(127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\])(:\d{1,5})?$/i;

/**
 * Same-origin check for state-changing requests.
 *
 * The server can't trust its own idea of "this origin" (Next normalizes request.url, and a
 * reverse proxy rewrites Host), so:
 * - with UI_PUBLIC_ORIGIN set, Origin must equal it exactly (deployments);
 * - otherwise Origin must match the Host header AND that host must be loopback (local use).
 *   A DNS-rebinding page (Host: attacker's name pointing at 127.0.0.1) is therefore refused.
 * Sec-Fetch-Site, when the browser sends it, must say same-origin.
 */
export function requireSameOrigin(request: Request): void {
  const origin = request.headers.get("origin");
  const site = request.headers.get("sec-fetch-site");
  const { UI_PUBLIC_ORIGIN } = serverConfig();
  let ok = false;
  if (origin && (site === null || site === "same-origin")) {
    if (UI_PUBLIC_ORIGIN) {
      ok = origin === UI_PUBLIC_ORIGIN;
    } else {
      const host = request.headers.get("host");
      try {
        ok = host !== null && LOOPBACK.test(host) && new URL(origin).host === host.toLowerCase();
      } catch {
        ok = false;
      }
    }
  }
  if (!ok) {
    const client = clientAddress(request.headers);
    auditThrottled("csrf.rejected", client, { reason: "origin", client });
    throw new BffError(403, "csrf_failed", messageFor("csrf_failed"));
  }
}

/** State-changing requests: same origin AND a valid per-session CSRF token. */
export async function requireCsrf(request: Request, session: Session): Promise<void> {
  requireSameOrigin(request);
  const ok = await verifyCsrfToken(request.headers.get(CSRF_HEADER), session, serverConfig().UI_SESSION_SECRET);
  if (!ok) {
    const client = clientAddress(request.headers);
    auditThrottled("csrf.rejected", client, { reason: "token", client });
    throw new BffError(403, "csrf_failed", messageFor("csrf_failed"));
  }
}

/** Server components: the current session, or null. */
export async function currentSession(): Promise<Session | null> {
  const store = await cookies();
  return liveSession(store.get(cookieName())?.value);
}

export async function csrfTokenForSession(session: Session): Promise<string> {
  return csrfTokenFor(session, serverConfig().UI_SESSION_SECRET);
}

export function sessionCookie(value: string, maxAge: number) {
  const insecure = serverConfig().UI_INSECURE_COOKIES === "true";
  return {
    name: cookieName(),
    value,
    httpOnly: true,
    secure: !insecure,
    sameSite: "strict" as const,
    path: "/",
    maxAge,
  };
}

export function setCookieHeader(cookie: ReturnType<typeof sessionCookie>): string {
  return [
    `${cookie.name}=${cookie.value}`,
    "Path=/",
    `Max-Age=${cookie.maxAge}`,
    "HttpOnly",
    "SameSite=Strict",
    ...(cookie.secure ? ["Secure"] : []),
  ].join("; ");
}
