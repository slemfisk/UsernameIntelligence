import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { POST as login } from "@/app/api/auth/login/route";
import { POST as logout } from "@/app/api/auth/logout/route";
import { GET as categories } from "@/app/api/categories/route";
import { GET as health } from "@/app/api/health/route";
import * as cancelRoute from "@/app/api/jobs/[id]/cancel/route";
import { GET as exportJob } from "@/app/api/jobs/[id]/export/route";
import { GET as results } from "@/app/api/jobs/[id]/results/route";
import { GET as getJob } from "@/app/api/jobs/[id]/route";
import { GET as listJobs, POST as createJob } from "@/app/api/jobs/route";
import { GET as sites } from "@/app/api/sites/route";

import { api } from "@/lib/server/api";

import { API_TOKEN, body, configure, ctx, ORIGIN, PASSWORD, req, sessionCookie } from "../support/bff";

const cancel = cancelRoute.POST;
import { job, JOB_ID, page, result } from "../support/fixtures";
import { json, MockUpstream } from "../support/mock-upstream";

const upstream = new MockUpstream();

beforeAll(async () => {
  await upstream.start();
});
afterAll(async () => {
  await upstream.stop();
});
beforeEach(async () => {
  upstream.reset();
  await configure(upstream);
});

const validScan = { usernames: ["alice"], categories: null, include_nsfw: false, concurrency: 4, acknowledged: true };

describe("authentication", () => {
  it.each([
    ["GET /api/jobs", () => req("/api/jobs", { auth: false }).then((r) => listJobs(r))],
    ["GET /api/health", () => req("/api/health", { auth: false }).then((r) => health(r))],
    ["GET /api/jobs/:id", () => req(`/api/jobs/${JOB_ID}`, { auth: false }).then((r) => getJob(r, ctx(JOB_ID)))],
    [
      "GET results",
      () => req(`/api/jobs/${JOB_ID}/results`, { auth: false }).then((r) => results(r, ctx(JOB_ID))),
    ],
    ["GET export", () => req(`/api/jobs/${JOB_ID}/export`, { auth: false }).then((r) => exportJob(r, ctx(JOB_ID)))],
  ])("%s without a session is refused before any upstream call", async (_, call) => {
    const res = await body(await call());
    expect(res.status).toBe(401);
    expect(res.json).toMatchObject({ error: { code: "unauthorized" } });
    expect(upstream.requests).toHaveLength(0);
  });

  it.each([
    [
      "tampered payload",
      async () => {
        const { cookie } = await sessionCookie();
        const [name, value = ""] = cookie.split("=");
        const [payload = "", sig] = value.split(".");
        const flipped = payload.slice(0, 5) + (payload[5] === "x" ? "y" : "x") + payload.slice(6);
        return `${name}=${flipped}.${sig}`;
      },
    ],
    [
      "non-canonical signature",
      async () => {
        // 32 signature bytes = 43 base64url digits: the last digit's lowest bit is padding, so
        // flipping it spells the *same* bytes differently; only the canonical form is accepted
        const digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        const { cookie } = await sessionCookie();
        const last = cookie.at(-1) ?? "A";
        return cookie.slice(0, -1) + digits[digits.indexOf(last) ^ 1];
      },
    ],
    ["foreign secret", async () => (await sessionCookie("another-secret-0123456789abcdef0123456789")).cookie],
    ["garbage", async () => "__Host-ui_session=not.a.session"],
  ])("a %s session cookie is refused", async (_, make) => {
    const request = new Request(`${ORIGIN}/api/jobs`, { headers: { cookie: await make() } });
    expect((await listJobs(request)).status).toBe(401);
    expect(upstream.requests).toHaveLength(0);
  });

  it("a valid session reaches the API with the server-side token only", async () => {
    upstream.on("/api/v1/jobs", (_r, res) => json(res, 200, page([job()])));
    const request = await req("/api/jobs", {
      headers: { authorization: "Bearer attacker-token", "x-forwarded-host": "evil.test", "x-custom": "1" },
    });
    const res = await body(await listJobs(request));
    expect(res.status).toBe(200);
    const sent = upstream.last();
    expect(sent.headers.authorization).toBe(`Bearer ${API_TOKEN}`);
    expect(sent.headers.cookie).toBeUndefined(); // the dashboard cookie never leaves the BFF
    expect(sent.headers["x-forwarded-host"]).toBeUndefined();
    expect(sent.headers["x-custom"]).toBeUndefined();
    expect(res.text).not.toContain(API_TOKEN);
  });
});

describe("CSRF and origin checks on state-changing requests", () => {
  it("creates a job with a valid token and same origin", async () => {
    upstream.on("POST /api/v1/jobs", (_r, res) => json(res, 201, job()));
    const res = await createJob(await req("/api/jobs", { method: "POST", body: validScan }));
    expect(res.status).toBe(201);
    expect(JSON.parse(upstream.last().body)).toEqual({
      usernames: ["alice"],
      categories: null,
      include_nsfw: false,
      concurrency: 4, // "acknowledged" stays in the dashboard
    });
  });

  it.each([
    ["missing token", { csrf: false }],
    ["wrong token", { headers: { "x-csrf-token": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" } }],
    ["cross origin", { headers: { origin: "https://evil.test" } }],
    ["no origin", { headers: { origin: "" } }],
    ["cross-site fetch metadata", { headers: { "sec-fetch-site": "cross-site" } }],
  ] as const)("refuses %s", async (_, extra) => {
    const request = await req(`/api/jobs/${JOB_ID}/cancel`, { method: "POST", ...extra });
    const res = await body(await cancel(request, ctx(JOB_ID)));
    expect(res.status).toBe(403);
    expect(res.json).toMatchObject({ error: { code: "csrf_failed" } });
    expect(upstream.requests).toHaveLength(0);
  });

  describe("without UI_PUBLIC_ORIGIN (local use)", () => {
    beforeEach(async () => {
      await configure(upstream, { UI_PUBLIC_ORIGIN: "" });
    });

    const loginFrom = (host: string, origin: string) =>
      new Request(`${ORIGIN}/api/auth/login`, {
        method: "POST",
        // Next may normalize request.url (here: dash.test); the Host header is what the browser used
        headers: { host, origin, "content-type": "application/json", "x-forwarded-for": `${host}-${origin}` },
        body: JSON.stringify({ password: PASSWORD }),
      });

    it.each([
      ["127.0.0.1:3100", "http://127.0.0.1:3100"],
      ["localhost:3000", "http://localhost:3000"],
      ["[::1]:3000", "http://[::1]:3000"],
    ])("accepts loopback host %s with matching origin", async (host, origin) => {
      expect((await login(loginFrom(host, origin))).status).toBe(200);
    });

    it.each([
      ["evil.test:3100", "http://evil.test:3100", "DNS rebinding: attacker's name pointing at 127.0.0.1"],
      ["127.0.0.1:3100", "http://localhost:3100", "origin and host differ"],
      ["dashboard.example", "https://dashboard.example", "non-loopback host needs UI_PUBLIC_ORIGIN"],
    ])("refuses host %s origin %s (%s)", async (host, origin) => {
      expect((await login(loginFrom(host, origin))).status).toBe(403);
    });
  });

  it("a token from another session is refused", async () => {
    const other = await sessionCookie();
    const request = await req(`/api/jobs/${JOB_ID}/cancel`, { method: "POST", headers: { "x-csrf-token": other.csrf } });
    expect((await cancel(request, ctx(JOB_ID))).status).toBe(403);
  });

  it("cancel only accepts POST", () => {
    expect(Object.keys(cancelRoute).filter((k) => /^[A-Z]+$/.test(k))).toEqual(["POST"]);
  });
});

describe("no arbitrary destinations or parameters", () => {
  it.each(["../../admin", "0123", `${JOB_ID}/../../x`, "ABCDEF0123456789ABCDEF0123456789", "%2e%2e"])(
    "job id %s never reaches the API",
    async (id) => {
      const res = await body(await getJob(await req(`/api/jobs/x`), ctx(id)));
      expect(res.status).toBe(404);
      expect(upstream.requests).toHaveLength(0);
    },
  );

  it("only allowlisted query parameters are forwarded", async () => {
    upstream.on("/api/v1/jobs", (_r, res) => json(res, 200, page([])));
    await listJobs(await req("/api/jobs?url=https://evil.test&host=x&limit=10&state=pending&state=running"));
    const q = upstream.last().query;
    expect([...q.keys()].sort()).toEqual(["limit", "offset", "state", "state"]);
    expect(q.getAll("state")).toEqual(["pending", "running"]);
    expect(upstream.last().path).toBe("/api/v1/jobs");
  });

  it("forwards result filters exactly", async () => {
    upstream.on(`/api/v1/jobs/${JOB_ID}/results`, (_r, res) =>
      json(res, 200, { ...page([result()]), job_id: JOB_ID, state: "completed" }),
    );
    const request = await req(`/api/jobs/${JOB_ID}/results?verdict=found&username=alice&site_id=github&category=coding&offset=50&limit=25&evil=1`);
    expect((await results(request, ctx(JOB_ID))).status).toBe(200);
    expect(Object.fromEntries(upstream.last().query)).toEqual({
      verdict: "found",
      username: "alice",
      site_id: "github",
      category: "coding",
      offset: "50",
      limit: "25",
    });
  });

  it.each([
    "verdict=maybe",
    "category=forums",
    "limit=1000",
    "offset=-1",
    "site_id=../x",
  ])("rejects invalid result query %s", async (q) => {
    const res = await body(await results(await req(`/api/jobs/${JOB_ID}/results?${q}`), ctx(JOB_ID)));
    expect(res.status).toBe(422);
    expect(upstream.requests).toHaveLength(0);
  });

  it("sites: include_nsfw and repeated categories", async () => {
    upstream.on("/api/v1/sites", (_r, res) =>
      json(res, 200, { ...page([]), dataset_version: "v", dataset_sha256: "s" }),
    );
    await sites(await req("/api/sites?include_nsfw=true&category=social&category=coding"));
    expect(upstream.last().query.getAll("category")).toEqual(["social", "coding"]);
    expect(upstream.last().query.get("include_nsfw")).toBe("true");
  });
});

describe("scan input validation", () => {
  it.each([
    [{ ...validScan, usernames: ["https://evil.test/x"] }, "not a URL"],
    [{ ...validScan, usernames: ["a/b"] }, "not a URL"],
    [{ ...validScan, usernames: ["two words"] }, "spaces"],
    [{ ...validScan, usernames: ["a", "b", "c", "d", "e", "f"] }, "at most 5"],
    [{ ...validScan, usernames: ["a", "a"] }, "unique"],
    [{ ...validScan, concurrency: 9 }, "concurrency"],
    [{ ...validScan, acknowledged: false }, "acceptable-use"],
    [{ ...validScan, url: "https://evil.test" }, "url"],
  ])("rejects %j", async (scan, hint) => {
    const res = await body(await createJob(await req("/api/jobs", { method: "POST", body: scan })));
    expect(res.status).toBe(422);
    expect(JSON.stringify(res.json)).toContain(hint);
    expect(upstream.requests).toHaveLength(0);
  });
});

describe("error mapping", () => {
  it.each([
    [429, { error: { code: "rate_limited", message: "too many requests" } }, { "Retry-After": "7" }, 429, "rate_limited"],
    [503, { error: { code: "storage_unavailable", message: "x" } }, {}, 503, "storage_unavailable"],
    [507, { error: { code: "storage_full", message: "x" } }, {}, 507, "storage_full"],
    [404, { error: { code: "not_found", message: "job not found" } }, {}, 404, "not_found"],
    [422, { error: { code: "too_many_usernames", message: "at most 5 usernames per job" } }, {}, 422, "too_many_usernames"],
    [500, { error: { code: "internal_error", message: "Traceback: secret detail" } }, {}, 502, "bad_upstream_response"],
    [401, { error: { code: "unauthorized", message: "bad token" } }, {}, 502, "api_auth_failed"],
  ] as [number, unknown, Record<string, string>, number, string][])(
    "upstream %i becomes %i %s",
    async (status, payload, headers, expected, code) => {
    upstream.on(`/api/v1/jobs/${JOB_ID}`, (_r, res) => json(res, status, payload, headers));
    const res = await getJob(await req(`/api/jobs/${JOB_ID}`), ctx(JOB_ID));
    const out = await body(res);
    expect(out.status).toBe(expected);
    expect(out.json).toMatchObject({ error: { code } });
    expect(out.text).not.toContain("Traceback");
    if (headers["Retry-After"]) expect(res.headers.get("retry-after")).toBe("7");
    },
  );

  it("detailed validation messages pass through; others are replaced", async () => {
    upstream.on("POST /api/v1/jobs", (_r, res) =>
      json(res, 422, { error: { code: "no_sites", message: "no enabled site matches the selected categories" } }),
    );
    const out = await body(await createJob(await req("/api/jobs", { method: "POST", body: validScan })));
    expect(out.json).toEqual({ error: { code: "no_sites", message: "no enabled site matches the selected categories" } });
  });

  it("an unreachable API is a clean 502", async () => {
    await configure(upstream, { UI_API_BASE_URL: "http://127.0.0.1:1" });
    const out = await body(await listJobs(await req("/api/jobs")));
    expect(out.status).toBe(502);
    expect(out.json).toMatchObject({ error: { code: "api_unavailable" } });
  });

  it("a hanging API times out", async () => {
    await configure(upstream, { UI_API_TIMEOUT_MS: "200" });
    upstream.on("/api/v1/jobs", () => undefined); // never answers
    const started = Date.now();
    const out = await body(await listJobs(await req("/api/jobs")));
    expect(out.status).toBe(504);
    expect(out.json).toMatchObject({ error: { code: "api_timeout" } });
    expect(Date.now() - started).toBeLessThan(2000);
  });

  it("oversized responses are refused", async () => {
    upstream.on("/api/v1/jobs", (_r, res) => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(`{"pad":"${"x".repeat(2 * 1024 * 1024)}"}`);
    });
    const out = await body(await listJobs(await req("/api/jobs")));
    expect(out.status).toBe(502);
    expect(out.json).toMatchObject({ error: { code: "response_too_large" } });
  });

  it("responses that don't match the schema are refused", async () => {
    upstream.on("/api/v1/categories", (_r, res) => json(res, 200, { items: "nope" }));
    const out = await body(await categories(await req("/api/categories")));
    expect(out.status).toBe(502);
    expect(out.json).toMatchObject({ error: { code: "bad_upstream_response" } });
  });

  it("dataset readiness: fetched server-side with the token, schema-checked", async () => {
    let auth: string | undefined;
    const report = {
      dataset_version: "v",
      dataset_sha256: "s",
      refused: false,
      live_report: null,
      live_report_ignored: null,
      totals: { total: 0 },
      last_verified: null,
      sites: [],
    };
    upstream.on("/api/v1/datasets/readiness", (r, res) => {
      auth = r.headers.authorization;
      json(res, 200, report);
    });
    expect((await api.readiness()).totals.total).toBe(0);
    expect(auth).toBe(`Bearer ${API_TOKEN}`);
    upstream.on("/api/v1/datasets/readiness", (_r, res) => json(res, 200, { ...report, sites: [{ status: "verified" }] }));
    await expect(api.readiness()).rejects.toMatchObject({ code: "bad_upstream_response" });
    // the API's documented refusal passes through with its own explanation, not a generic 502
    upstream.on("/api/v1/datasets/readiness", (_r, res) =>
      json(res, 503, { error: { code: "readiness_unavailable", message: "the dataset file changed since start" } }),
    );
    await expect(api.readiness()).rejects.toMatchObject({ status: 503, code: "readiness_unavailable" });
  });

  it("upstream redirects are never followed", async () => {
    upstream.on("/api/v1/jobs", (_r, res) => {
      res.writeHead(302, { Location: "http://127.0.0.1:1/elsewhere" });
      res.end();
    });
    const out = await body(await listJobs(await req("/api/jobs")));
    expect(out.status).toBe(502);
    expect(upstream.requests).toHaveLength(1);
  });

  it("unsafe profile URLs from upstream are rejected, not rendered", async () => {
    upstream.on(`/api/v1/jobs/${JOB_ID}/results`, (_r, res) =>
      json(res, 200, { ...page([result({ url: "javascript:alert(1)" })]), job_id: JOB_ID, state: "completed" }),
    );
    expect((await results(await req(`/api/jobs/${JOB_ID}/results`), ctx(JOB_ID))).status).toBe(502);
  });

  it("health passes a shutting-down API through as data", async () => {
    upstream.on("/health", (_r, res) => json(res, 503, { status: "shutting_down" }));
    const out = await body(await health(await req("/api/health")));
    expect(out).toMatchObject({ status: 200, json: { status: "shutting_down" } });
  });
});

describe("export", () => {
  it("streams the file with headers built by the dashboard", async () => {
    upstream.on(`/api/v1/jobs/${JOB_ID}/export`, (_r, res) => {
      res.writeHead(200, {
        "Content-Type": "text/csv",
        "Content-Disposition": 'attachment; filename="../../etc/passwd.csv"',
        "Set-Cookie": "upstream=1",
      });
      res.end("﻿record_type,username\r\nresult,'=cmd\r\n");
    });
    const res = await exportJob(await req(`/api/jobs/${JOB_ID}/export?format=csv`), ctx(JOB_ID));
    expect(res.status).toBe(200);
    expect(res.headers.get("content-disposition")).toBe(`attachment; filename="scan-${JOB_ID}.csv"`);
    expect(res.headers.get("set-cookie")).toBeNull();
    expect(await res.text()).toContain("'=cmd"); // formula guard from the API is preserved
    expect(upstream.last().query.get("format")).toBe("csv");
  });

  it("rejects unknown formats", async () => {
    expect((await exportJob(await req(`/api/jobs/${JOB_ID}/export?format=xlsx`), ctx(JOB_ID))).status).toBe(422);
  });

  it("maps export_too_large", async () => {
    upstream.on(`/api/v1/jobs/${JOB_ID}/export`, (_r, res) =>
      json(res, 413, { error: { code: "export_too_large", message: "x" } }),
    );
    const out = await body(await exportJob(await req(`/api/jobs/${JOB_ID}/export`), ctx(JOB_ID)));
    expect(out).toMatchObject({ status: 413, json: { error: { code: "export_too_large" } } });
  });
});

describe("login and logout", () => {
  const loginReq = (password: unknown, ip: string, origin = ORIGIN) =>
    new Request(`${ORIGIN}/api/auth/login`, {
      method: "POST",
      headers: { "content-type": "application/json", origin, "x-forwarded-for": ip },
      body: JSON.stringify({ password }),
    });

  it("sets a hardened session cookie on success", async () => {
    const res = await login(loginReq(PASSWORD, "10.0.0.1"));
    expect(res.status).toBe(200);
    const cookie = res.headers.get("set-cookie") ?? "";
    expect(cookie).toMatch(/^__Host-ui_session=/);
    for (const attr of ["HttpOnly", "SameSite=Strict", "Secure", "Path=/"]) expect(cookie).toContain(attr);
    expect(cookie).not.toContain(PASSWORD);
  });

  it("refuses a wrong password without detail", async () => {
    const out = await body(await login(loginReq("nope", "10.0.0.2")));
    expect(out).toMatchObject({ status: 401, json: { error: { code: "login_failed" } } });
  });

  it("refuses cross-origin login posts", async () => {
    expect((await login(loginReq(PASSWORD, "10.0.0.3", "https://evil.test"))).status).toBe(403);
  });

  it("rate-limits repeated attempts per client", async () => {
    const codes = [];
    for (let i = 0; i < 7; i++) codes.push((await login(loginReq("wrong", "10.0.0.4"))).status);
    expect(codes.slice(0, 5)).toEqual([401, 401, 401, 401, 401]);
    expect(codes.slice(5)).toEqual([429, 429]);
    expect((await login(loginReq(PASSWORD, "10.0.0.5"))).status).toBe(200); // other clients unaffected
  });

  it("logout clears the cookie and requires CSRF", async () => {
    expect((await logout(await req("/api/auth/logout", { method: "POST", csrf: false }))).status).toBe(403);
    const res = await logout(await req("/api/auth/logout", { method: "POST" }));
    expect(res.status).toBe(200);
    expect(res.headers.get("set-cookie")).toMatch(/^__Host-ui_session=; Path=\/; Max-Age=0/);
  });
});
