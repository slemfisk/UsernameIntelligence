import { type NextRequest, NextResponse } from "next/server";

import { serverConfig } from "@/lib/server/config";
import { newNonce, pageCsp } from "@/lib/server/csp";
import { readCookie, sessionCookieName, verifySession } from "@/lib/server/session";

/**
 * Runs before every route except static assets:
 * 1. Host validation: only the public origin's host (UI_PUBLIC_ORIGIN) or a loopback host
 *    (local use, container health checks). Anything else gets 421, so a forged Host can't
 *    poison absolute URLs or reach the app through an unexpected name (DNS rebinding).
 * 2. Pages: a fresh CSP nonce per response (see csp.ts).
 * 3. An optimistic session filter: no valid session cookie -> /login (pages) or 401 (API).
 *    Route handlers and the dashboard layout re-check the session against the server-side
 *    registry, so this file is not the security boundary for authentication.
 */

const LOOPBACK_HOST = /^(127\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|\[::1\])(:\d{1,5})?$/i;
const PUBLIC_PATHS = ["/login", "/api/auth/login", "/api/live", "/api/ready"];

function hostAllowed(host: string | null, publicOrigin: string | undefined): boolean {
  if (!host) return false;
  if (LOOPBACK_HOST.test(host)) return true;
  return publicOrigin !== undefined && new URL(publicOrigin).host === host.toLowerCase();
}

function json(status: number, code: string, message: string): NextResponse {
  return NextResponse.json({ error: { code, message } }, { status, headers: { "Cache-Control": "no-store" } });
}

export async function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  let config;
  try {
    config = serverConfig();
  } catch {
    return json(503, "internal_error", "The dashboard is not configured.");
  }
  if (!hostAllowed(request.headers.get("host"), config.UI_PUBLIC_ORIGIN)) {
    return new NextResponse("Misdirected request", { status: 421, headers: { "Cache-Control": "no-store" } });
  }

  const isApi = pathname.startsWith("/api/");
  const isPublic = PUBLIC_PATHS.includes(pathname);
  if (!isPublic) {
    const name = sessionCookieName(config.UI_INSECURE_COOKIES === "true");
    const session = await verifySession(readCookie(request.headers.get("cookie"), name), config.UI_SESSION_SECRET);
    if (!session) {
      if (isApi) return json(401, "unauthorized", "Your dashboard session has ended. Sign in again.");
      // Next.js needs an absolute Location. Deployments build it from UI_PUBLIC_ORIGIN, never
      // from the Host header; without it, Host was just validated to be a loopback name.
      const login = new URL("/login", config.UI_PUBLIC_ORIGIN ?? request.url);
      if (pathname !== "/") login.searchParams.set("next", `${pathname}${search}`);
      return NextResponse.redirect(login, { status: 307, headers: { "Cache-Control": "no-store" } });
    }
  }
  if (isApi) return NextResponse.next(); // API routes get their headers from next.config.ts

  const csp = pageCsp(newNonce(), process.env.NODE_ENV !== "production");
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("content-security-policy", csp); // Next.js takes the nonce from here
  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico|icon.svg|robots.txt).*)"],
};
