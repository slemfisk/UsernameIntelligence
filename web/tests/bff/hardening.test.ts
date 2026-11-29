/**
 * Phase 7: forwarded-header trust, revocable sessions, audit logging, request correlation,
 * the nonce-based CSP, Host validation and the public liveness/readiness routes.
 * Local mock upstream only.
 */
import { NextRequest } from "next/server";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { POST as login } from "@/app/api/auth/login/route";
import { POST as logoutAll } from "@/app/api/auth/logout-all/route";
import { POST as logout } from "@/app/api/auth/logout/route";
import { GET as listJobs } from "@/app/api/jobs/route";
import { GET as live } from "@/app/api/live/route";
import { GET as ready } from "@/app/api/ready/route";
import { cleanText } from "@/lib/server/audit";
import { clientAddress } from "@/lib/server/request-context";
import { SESSION_COOKIE_SECURE } from "@/lib/server/session";
import { sessionStore } from "@/lib/server/session-store";
import { proxy } from "@/proxy";
import nextConfig from "../../next.config";

import { API_TOKEN, configure, ORIGIN, PASSWORD, req, sessionCookie } from "../support/bff";
import { page } from "../support/fixtures";
import { json, MockUpstream } from "../support/mock-upstream";

const upstream = new MockUpstream();
let logged: string[] = [];

beforeAll(async () => {
  await upstream.start();
});
afterAll(async () => {
  await upstream.stop();
});
beforeEach(async () => {
  upstream.reset();
  sessionStore.revokeAll();
  await configure(upstream);
  upstream.on("/api/v1/jobs", (_req, res) => json(res, 200, page([])));
  logged = [];
  vi.spyOn(process.stdout, "write").mockImplementation((chunk: string | Uint8Array) => {
    logged.push(String(chunk));
    return true;
  });
});
afterEach(() => {
  vi.restoreAllMocks();
});

const events = () => logged.map((line) => JSON.parse(line) as Record<string, unknown>);

function loginRequest(password: string, xff?: string, cookie?: string): Request {
  const headers: Record<string, string> = { origin: ORIGIN, "content-type": "application/json" };
  if (xff) headers["x-forwarded-for"] = xff;
  if (cookie) headers.cookie = cookie;
  return new Request(`${ORIGIN}/api/auth/login`, { method: "POST", headers, body: JSON.stringify({ password }) });
}

function cookieFrom(response: Response): string {
  return (response.headers.get("set-cookie") ?? "").split(";")[0] ?? "";
}

async function jobsWith(cookie: string): Promise<number> {
  return (await listJobs(new Request(`${ORIGIN}/api/jobs`, { headers: { cookie } }))).status;
}

describe("forwarded-header trust", () => {
  const h = (xff?: string) => new Headers(xff ? { "x-forwarded-for": xff } : {});

  it("ignores X-Forwarded-For without a configured proxy", () => {
    expect(clientAddress(h("203.0.113.9"), 0)).toBe("direct");
    expect(clientAddress(h(), 0)).toBe("direct");
  });

  it("takes the entry written by the outermost trusted proxy, never the client's own", () => {
    // the client sent "1.1.1.1"; our proxy appended the address it saw
    expect(clientAddress(h("1.1.1.1, 198.51.100.7"), 1)).toBe("198.51.100.7");
    expect(clientAddress(h("1.1.1.1, 198.51.100.7, 10.0.0.2"), 2)).toBe("198.51.100.7");
    expect(clientAddress(h("2001:db8::1"), 1)).toBe("2001:db8::1");
  });

  it.each([["not-an-ip"], [""], ["1.1.1.1, <script>"], ["999.1.1.1"]])("treats %j as unknown", (value) => {
    expect(clientAddress(h(value), 1)).toBe("unknown");
  });

  it("needs as many entries as trusted hops", () => {
    expect(clientAddress(h("198.51.100.7"), 2)).toBe("unknown");
  });

  it("without a proxy, rotating X-Forwarded-For buys no extra login attempts", async () => {
    await configure(upstream, { UI_TRUSTED_PROXY_HOPS: "0" });
    const codes = [];
    for (let i = 0; i < 6; i++) codes.push((await login(loginRequest("wrong", `203.0.113.${i}`))).status);
    expect(codes).toEqual([401, 401, 401, 401, 401, 429]);
  });
});

describe("revocable sessions", () => {
  it("a session from login lives in the registry until revoked", async () => {
    const cookie = cookieFrom(await login(loginRequest(PASSWORD, "198.51.100.20")));
    expect(await jobsWith(cookie)).toBe(200);
    expect(sessionStore.revoke(await sessionFromCookie(cookie))).toBe(true);
    expect(await jobsWith(cookie)).toBe(401); // the signature is still valid; the session is not
  });

  it("logging out one session leaves others alone", async () => {
    const other = await sessionCookie();
    expect((await logout(await req("/api/auth/logout", { method: "POST" }))).status).toBe(200);
    expect(await jobsWith(other.cookie)).toBe(200);
  });

  it("logout revokes the presented session server-side", async () => {
    const mine = await sessionCookie();
    expect(await jobsWith(mine.cookie)).toBe(200);
    const res = await logout(await reqWith(mine, "/api/auth/logout"));
    expect(res.status).toBe(200);
    expect(await jobsWith(mine.cookie)).toBe(401); // replaying the old cookie fails
  });

  it("sign out everywhere ends every session", async () => {
    const a = await sessionCookie();
    const b = await sessionCookie();
    const res = await logoutAll(await reqWith(a, "/api/auth/logout-all"));
    expect(res.status).toBe(200);
    expect(await jobsWith(a.cookie)).toBe(401);
    expect(await jobsWith(b.cookie)).toBe(401);
    expect(events().find((e) => e.event === "auth.logout_all")).toMatchObject({ revoked: 2 });
  });

  it("sign out everywhere needs CSRF like any state change", async () => {
    const a = await sessionCookie();
    const request = new Request(`${ORIGIN}/api/auth/logout-all`, {
      method: "POST",
      headers: { cookie: a.cookie, origin: ORIGIN },
    });
    expect((await logoutAll(request)).status).toBe(403);
    expect(await jobsWith(a.cookie)).toBe(200);
  });

  it("a correctly signed cookie unknown to the registry (e.g. from before a restart) is refused", async () => {
    const stale = await sessionCookie(undefined, false);
    expect(await jobsWith(stale.cookie)).toBe(401);
  });

  it("a new login never keeps the session ID it was presented with", async () => {
    const old = await sessionCookie();
    const res = await login(loginRequest(PASSWORD, "198.51.100.21", old.cookie));
    expect(res.status).toBe(200);
    expect(await jobsWith(old.cookie)).toBe(401);
    expect(await jobsWith(cookieFrom(res))).toBe(200);
  });

  it("idle and absolute expiry are enforced server-side", () => {
    const now = 1_000_000;
    sessionStore.create("idle", now + 3_600_000, now);
    expect(sessionStore.touch("idle", 60_000, now + 59_000)).toBe(true);
    expect(sessionStore.touch("idle", 60_000, now + 59_000 + 60_000)).toBe(false);
    expect(sessionStore.touch("idle", 60_000, now + 59_000)).toBe(false); // gone for good
    sessionStore.create("abs", now + 10_000, now);
    expect(sessionStore.touch("abs", 60_000, now + 10_000)).toBe(false);
  });

  it("the registry is bounded", () => {
    for (let i = 0; i < 150; i++) sessionStore.create(`s${i}`, Date.now() + 60_000);
    expect(sessionStore.size()).toBe(100);
    expect(sessionStore.touch("s0", 60_000)).toBe(false); // the oldest were evicted
    expect(sessionStore.touch("s149", 60_000)).toBe(true);
  });
});

async function sessionFromCookie(cookie: string): Promise<string> {
  const { verifySession } = await import("@/lib/server/session");
  const value = cookie.slice(`${SESSION_COOKIE_SECURE}=`.length);
  const session = await verifySession(value, "test-session-secret-0123456789abcdef01234");
  if (!session) throw new Error("not a session cookie");
  return session.sid;
}

async function reqWith(s: { cookie: string; csrf: string }, path: string): Promise<Request> {
  return new Request(`${ORIGIN}${path}`, {
    method: "POST",
    headers: { cookie: s.cookie, origin: ORIGIN, "x-csrf-token": s.csrf },
  });
}

describe("audit log", () => {
  it("records login failures and successes without secrets, one JSON object per line", async () => {
    await login(loginRequest("wrong-password-123", "198.51.100.30"));
    const ok = await login(loginRequest(PASSWORD, "198.51.100.30"));
    const text = logged.join("");
    expect(text).not.toContain("wrong-password-123");
    expect(text).not.toContain(PASSWORD);
    expect(text).not.toContain(cookieFrom(ok).split("=")[1] ?? "never");
    expect(text).not.toContain(API_TOKEN);
    for (const line of logged) expect(line.trimEnd().split("\n")).toHaveLength(1);
    const [failed, succeeded] = events();
    expect(failed).toMatchObject({ event: "auth.login_failed", client: "198.51.100.30", level: "warn" });
    expect(succeeded).toMatchObject({ event: "auth.login_succeeded", client: "198.51.100.30" });
    expect(String(succeeded?.session)).toMatch(/^[0-9a-f]{12}$/); // a one-way reference only
    expect(failed?.request_id).toMatch(/^[0-9a-f]{32}$/);
  });

  it("escapes control and line-separator characters in untrusted text", () => {
    const evil = `a${String.fromCharCode(10)}b${String.fromCharCode(13)}c${String.fromCharCode(0x2028)}d${String.fromCharCode(27)}`;
    const out = cleanText(evil);
    expect(out).toBe("a<0a>b<0d>c<2028>d<1b>");
    expect(cleanText("x".repeat(300))).toHaveLength(203);
  });

  it("CSRF rejections are logged, at most once a minute per client", async () => {
    const a = await sessionCookie();
    for (let i = 0; i < 5; i++) {
      await logoutAll(new Request(`${ORIGIN}/api/auth/logout-all`, { method: "POST", headers: { cookie: a.cookie, origin: "https://evil.test", "x-forwarded-for": "198.51.100.40" } }));
    }
    expect(events().filter((e) => e.event === "csrf.rejected")).toHaveLength(1);
  });
});

describe("request correlation", () => {
  it("every BFF response has an ID, and the API call carries the same one", async () => {
    const mine = await sessionCookie();
    const res = await listJobs(new Request(`${ORIGIN}/api/jobs`, { headers: { cookie: mine.cookie, "x-request-id": "forged-by-browser" } }));
    const id = res.headers.get("x-request-id");
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    expect(upstream.requests.at(-1)?.headers["x-request-id"]).toBe(id); // never the browser's value
  });
});

describe("proxy: CSP, Host validation, redirects", () => {
  const page = (path: string, headers: Record<string, string> = {}) =>
    new NextRequest(`http://127.0.0.1:3000${path}`, { headers: { host: "127.0.0.1:3000", ...headers } });

  it("gives every page a fresh nonce and no inline-script allowance", async () => {
    const mine = await sessionCookie();
    const a = await proxy(page("/", { cookie: mine.cookie }));
    const b = await proxy(page("/", { cookie: mine.cookie }));
    const csp = a.headers.get("content-security-policy") ?? "";
    const script = csp.split(";").find((d) => d.trim().startsWith("script-src")) ?? "";
    expect(script).toMatch(/'nonce-[A-Za-z0-9+/]{22}=='/);
    expect(script).toContain("'strict-dynamic'");
    expect(script).not.toContain("'unsafe-inline'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).not.toBe(b.headers.get("content-security-policy")); // per response
    // Next.js reads the nonce from the request header the proxy forwards
    expect(a.headers.get("x-middleware-request-content-security-policy")).toBe(csp);
  });

  it("the login page gets a CSP without a session", async () => {
    const res = await proxy(page("/login"));
    expect(res.headers.get("content-security-policy")).toContain("'nonce-");
  });

  it("redirects without a session to the configured public origin (never the Host header)", async () => {
    const res = await proxy(page("/history?state=failed"));
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe(`${ORIGIN}/login?next=%2Fhistory%3Fstate%3Dfailed`);
  });

  it.each([["evil.test"], ["dashboard.example.evil.test"], [""]])("refuses Host %j with 421", async (host) => {
    const request = new NextRequest(`http://127.0.0.1:3000/login`, { headers: { host } });
    expect((await proxy(request)).status).toBe(421);
  });

  it("accepts the public origin's host and loopback hosts", async () => {
    const pub = new URL(ORIGIN).host;
    for (const host of [pub, "localhost:3000", "[::1]:3000"]) {
      const request = new NextRequest(`http://127.0.0.1:3000/login`, { headers: { host } });
      expect((await proxy(request)).status).toBe(200);
    }
  });

  it("API routes: 401 JSON without a session, never a page CSP", async () => {
    const res = await proxy(page("/api/jobs"));
    expect(res.status).toBe(401);
    const mine = await sessionCookie();
    const ok = await proxy(page("/api/jobs", { cookie: mine.cookie }));
    expect(ok.headers.get("content-security-policy")).toBeNull();
  });

  it("next.config: API responses get a no-document CSP; security headers everywhere", async () => {
    const rules = (await nextConfig.headers?.()) ?? [];
    const all = rules.find((r) => r.source === "/:path*")?.headers.map((x) => x.key) ?? [];
    for (const key of ["X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options", "Permissions-Policy", "Cross-Origin-Opener-Policy", "Cross-Origin-Resource-Policy"]) {
      expect(all).toContain(key);
    }
    expect(all).not.toContain("Content-Security-Policy"); // pages get theirs from the proxy
    const apiCsp = rules.find((r) => r.source === "/api/:path*")?.headers[0]?.value;
    expect(apiCsp).toBe("default-src 'none'; frame-ancestors 'none'; base-uri 'none'");
  });
});

describe("request bodies", () => {
  const post = (body: BodyInit, headers: Record<string, string>) =>
    new Request(`${ORIGIN}/api/auth/login`, {
      method: "POST",
      headers: { origin: ORIGIN, "x-forwarded-for": "198.51.100.60", ...headers },
      body,
      duplex: "half",
    } as RequestInit);

  it("the public login refuses an oversized declared body before reading it", async () => {
    const big = JSON.stringify({ password: "x".repeat(10_000) });
    const res = await login(post(big, { "content-type": "application/json", "content-length": String(big.length) }));
    expect(res.status).toBe(413);
  });

  it("an oversized streamed body (no Content-Length) is cut off at the cap", async () => {
    let sent = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        sent += 1024;
        controller.enqueue(new Uint8Array(1024).fill(97));
        if (sent > 1024 * 1024) controller.close();
      },
    });
    const res = await login(post(stream, { "content-type": "application/json" }));
    expect(res.status).toBe(413);
    expect(sent).toBeLessThan(64 * 1024); // stopped reading long before the 1 MiB the client offered
  });

  it.each([["text/plain"], ["application/x-www-form-urlencoded"], [""]])(
    "refuses content type %j with 415",
    async (type) => {
      const res = await login(post(JSON.stringify({ password: PASSWORD }), type ? { "content-type": type } : {}));
      expect(res.status).toBe(415);
    },
  );
});

describe("liveness and readiness", () => {
  it("liveness is public and says nothing else", async () => {
    const res = live();
    expect(await res.json()).toEqual({ status: "ok" });
  });

  it("readiness follows the API's readiness, without details", async () => {
    upstream.on("/health/ready", (_req, res) => json(res, 503, { status: "not_ready" }));
    const res = await ready();
    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({ status: "not_ready" });
  });
});
