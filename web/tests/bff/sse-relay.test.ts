import { setTimeout as sleep } from "node:timers/promises";

import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { GET as events } from "@/app/api/jobs/[id]/events/route";
import { GET as ready } from "@/app/api/ready/route";
import { beginDrain, openStreams, resetShutdownState } from "@/lib/server/shutdown";

import { API_TOKEN, configure, ctx, req } from "../support/bff";
import { JOB_ID, payload } from "../support/fixtures";
import { json, MockUpstream, sse } from "../support/mock-upstream";

const upstream = new MockUpstream();
const PATH = `/api/v1/jobs/${JOB_ID}/events`;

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

const event = (id: number, type: string, data: unknown) =>
  sse(id, type, { id, job_id: JOB_ID, type, timestamp: "2026-11-29T10:00:00+00:00", data });

async function readAll(stream: ReadableStream<Uint8Array>): Promise<string> {
  const decoder = new TextDecoder();
  let text = "";
  const reader = stream.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return text;
    text += decoder.decode(value, { stream: true });
  }
}

describe("SSE relay", () => {
  it("streams events as they happen (nothing buffered)", async () => {
    upstream.on(PATH, async (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write("retry: 3000\n\n");
      res.write(event(1, "job_started", payload()));
      await sleep(400);
      res.end(event(2, "job_completed", payload({ state: "completed" })));
    });
    const started = Date.now();
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    expect(res.headers.get("content-type")).toBe("text/event-stream; charset=utf-8");
    expect(res.headers.get("cache-control")).toContain("no-transform");
    expect(res.headers.get("x-accel-buffering")).toBe("no");
    const reader = res.body!.getReader();
    let first = "";
    while (!first.includes("job_started")) {
      const { value } = await reader.read();
      first += new TextDecoder().decode(value);
    }
    expect(Date.now() - started).toBeLessThan(350); // arrived before the upstream finished
    expect(first).not.toContain("job_completed");
    await reader.cancel();
  });

  it("preserves framing byte for byte (ids, resync and heartbeat frames)", async () => {
    const frames =
      "retry: 3000\n\n" +
      event(4, "progress", payload()) +
      sse(null, "progress", { id: 4, job_id: JOB_ID, type: "progress", timestamp: "2026-11-29T10:00:00+00:00", data: payload({ resync: true }) }) +
      sse(null, "heartbeat", { id: 4, job_id: JOB_ID, type: "heartbeat", timestamp: "2026-11-29T10:00:00+00:00", data: {} }) +
      event(5, "job_completed", payload({ state: "completed" }));
    upstream.on(PATH, (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.end(frames);
    });
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    expect(await readAll(res.body!)).toBe(frames);
    expect(upstream.last().headers.authorization).toBe(`Bearer ${API_TOKEN}`);
    expect(upstream.last().headers.accept).toBe("text/event-stream");
  });

  it.each([
    [{ headers: { "last-event-id": "42" } }, "", "42"], // what EventSource sends on reconnect
    [{}, "?lastEventId=17", "17"], // explicit resume (e.g. reopened page)
    [{ headers: { "last-event-id": "abc" } }, "", undefined],
    [{ headers: { "last-event-id": "-1" } }, "", undefined],
    [{ headers: { "last-event-id": "9".repeat(40) } }, "", undefined],
  ])("forwards a valid Last-Event-ID only (%j %s)", async (init, query, expected) => {
    upstream.on(PATH, (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.end("retry: 3000\n\n");
    });
    const res = await events(await req(`/api/jobs/${JOB_ID}/events${query}`, init), ctx(JOB_ID));
    await readAll(res.body!);
    expect(upstream.last().headers["last-event-id"]).toBe(expected);
  });

  it("a browser disconnect closes the upstream stream (and nothing else)", async () => {
    let writes = 0;
    upstream.on(PATH, async (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      for (let i = 1; i <= 50 && !res.destroyed; i++) {
        res.write(event(i, "progress", payload({ completed: i })));
        writes += 1;
        await sleep(20);
      }
      res.end();
    });
    const browser = new AbortController();
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`, { signal: browser.signal }), ctx(JOB_ID));
    const reader = res.body!.getReader();
    await reader.read();
    browser.abort(); // the tab closes
    await reader.cancel().catch(() => undefined);
    const deadline = Date.now() + 2000;
    while (upstream.closedConnections === 0 && Date.now() < deadline) await sleep(10);
    expect(upstream.closedConnections).toBe(1);
    expect(writes).toBeLessThan(50);
    // the relay never calls the cancel endpoint: only the stream ended
    expect(upstream.requests.map((r) => `${r.method} ${r.path}`)).toEqual([`GET ${PATH}`]);
  });

  it("maps upstream errors to JSON (EventSource sees a non-200 and stops)", async () => {
    upstream.on(PATH, (_r, res) => json(res, 404, { error: { code: "not_found", message: "job not found" } }));
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    expect(res.status).toBe(404);
    expect(await res.json()).toMatchObject({ error: { code: "not_found" } });
  });

  it("refuses a non-SSE upstream response", async () => {
    upstream.on(PATH, (_r, res) => json(res, 200, { not: "a stream" }));
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    expect(res.status).toBe(502);
  });

  it("requires a session and never reaches upstream without one", async () => {
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`, { auth: false }), ctx(JOB_ID));
    expect(res.status).toBe(401);
    expect(upstream.requests).toHaveLength(0);
  });

  it("rejects malformed job IDs before any upstream call", async () => {
    const res = await events(await req("/api/jobs/x/events"), ctx("../../health"));
    expect(res.status).toBe(404);
    expect(upstream.requests).toHaveLength(0);
  });

  it("ends cleanly when the upstream drops mid-stream (the browser then reconnects)", async () => {
    upstream.on(PATH, (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write(event(1, "job_started", payload()));
      setTimeout(() => res.destroy(), 50);
    });
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    const text = await readAll(res.body!);
    expect(text).toContain("job_started");
  });
});

describe("graceful shutdown", () => {
  afterEach(() => resetShutdownState());

  it("ends open relay streams cleanly on drain, refuses new ones, and reports not ready", async () => {
    upstream.on(PATH, async (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write(event(1, "job_started", payload()));
      await sleep(10_000); // a running scan: the upstream stream stays open
      res.end();
    });
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    const body = readAll(res.body as ReadableStream<Uint8Array>);
    await sleep(200);
    expect(openStreams()).toBe(1);
    const started = Date.now();
    beginDrain("SIGTERM");
    const text = await body; // the stream ENDS (EventSource reconnects), it isn't left hanging
    expect(Date.now() - started).toBeLessThan(2000);
    expect(text).toContain("job_started");
    expect(openStreams()).toBe(0);

    const refused = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    expect(refused.status).toBe(503);
    expect(await refused.json()).toMatchObject({ error: { code: "dashboard_draining" } });
    expect((await ready()).status).toBe(503);
  });

  it("releases tracking when a stream finishes normally", async () => {
    upstream.on(PATH, (_r, res) => {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.end(event(1, "job_completed", payload({ state: "completed" })));
    });
    const res = await events(await req(`/api/jobs/${JOB_ID}/events`), ctx(JOB_ID));
    await readAll(res.body as ReadableStream<Uint8Array>);
    expect(openStreams()).toBe(0);
  });
});
