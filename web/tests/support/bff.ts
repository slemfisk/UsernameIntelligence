/** Helpers for calling BFF route handlers directly with real Request objects. */
import { hashPassword } from "@/lib/server/password";
import { resetServerConfig } from "@/lib/server/config";
import { createSession, csrfTokenFor, SESSION_COOKIE_SECURE } from "@/lib/server/session";
import { sessionStore } from "@/lib/server/session-store";

import type { MockUpstream } from "./mock-upstream";

export const ORIGIN = "http://dash.test";
export const API_TOKEN = "test-api-token-0123456789abcdef0123456789";
export const SESSION_SECRET = "test-session-secret-0123456789abcdef01234";
export const PASSWORD = "correct horse battery staple";

let passwordHash: string | undefined;

/** Point the BFF at the mock upstream (cheap scrypt parameters for tests only). */
export async function configure(upstream: MockUpstream, extra: Record<string, string> = {}): Promise<void> {
  passwordHash ??= await hashPassword(PASSWORD, 2 ** 10);
  Object.assign(process.env, {
    UI_API_BASE_URL: upstream.url,
    UI_API_TOKEN: API_TOKEN,
    UI_SESSION_SECRET: SESSION_SECRET,
    UI_PASSWORD_HASH: passwordHash,
    UI_MAX_USERNAMES: "5",
    UI_MAX_CONCURRENCY: "8",
    UI_INSECURE_COOKIES: "false",
    UI_API_TIMEOUT_MS: "2000",
    UI_PUBLIC_ORIGIN: ORIGIN,
    UI_TRUSTED_PROXY_HOPS: "1", // tests model a dashboard behind one reverse proxy
    UI_SESSION_IDLE_MINUTES: "60",
    ...extra,
  });
  resetServerConfig();
}

/** A signed session cookie, registered as a live session unless `register` is false. */
export async function sessionCookie(
  secret = SESSION_SECRET,
  register = true,
): Promise<{ cookie: string; csrf: string; sid: string }> {
  const { value, session } = await createSession(secret, 1);
  if (register) sessionStore.create(session.sid, session.exp * 1000);
  return { cookie: `${SESSION_COOKIE_SECURE}=${value}`, csrf: await csrfTokenFor(session, secret), sid: session.sid };
}

type Init = {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
  auth?: boolean;
  csrf?: boolean;
  signal?: AbortSignal;
};

/** A browser-like same-origin request (session cookie, Origin, CSRF token by default). */
export async function req(path: string, init: Init = {}): Promise<Request> {
  const headers = new Headers(init.headers);
  if (init.auth !== false) {
    const { cookie, csrf } = await sessionCookie();
    headers.set("cookie", cookie);
    if (init.csrf !== false && (init.method ?? "GET") !== "GET" && !headers.has("x-csrf-token")) {
      headers.set("x-csrf-token", csrf);
    }
  }
  if ((init.method ?? "GET") !== "GET" && !headers.has("origin")) headers.set("origin", ORIGIN);
  if (init.body !== undefined) headers.set("content-type", "application/json");
  return new Request(`${ORIGIN}${path}`, {
    method: init.method ?? "GET",
    headers,
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    signal: init.signal,
  });
}

export const ctx = (id: string) => ({ params: Promise.resolve({ id }) });

export async function body(response: Response): Promise<{ status: number; json: unknown; text: string }> {
  const text = await response.text();
  let parsed: unknown = null;
  try {
    parsed = JSON.parse(text);
  } catch {
    parsed = null;
  }
  return { status: response.status, json: parsed, text };
}
