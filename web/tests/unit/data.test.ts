import { describe, expect, it } from "vitest";

import { initialLiveState, liveReducer } from "@/hooks/use-job-events";
import { formatDuration, percent } from "@/lib/format";
import { DatasetReadiness, Job, ResultRow } from "@/lib/schemas";
import { safeNextPath, ScanUsername, scanSchema, splitUsernames } from "@/lib/validation";

import { job, JOB_ID, payload, result } from "../support/fixtures";

describe("schemas", () => {
  it("accept API-shaped payloads", () => {
    expect(Job.parse(job())).toBeTruthy();
    expect(ResultRow.parse(result())).toBeTruthy();
  });

  it.each(["javascript:alert(1)", "data:text/html,x", "//evil.test", "vbscript:x"])(
    "refuse unsafe profile URL %s",
    (url) => {
      expect(ResultRow.safeParse(result({ url })).success).toBe(false);
    },
  );

  it("accept results with or without a Phase 8 explanation, but not a malformed one", () => {
    const explanation = {
      rule: "status_and_existence_signature",
      decisive: ["e_string_json_structural"],
      conflicting: [],
      uncertainty: null,
      affected_by_blocking: false,
      transport_error: null,
    };
    expect(ResultRow.safeParse(result()).success).toBe(true); // stored before Phase 8
    expect(ResultRow.safeParse(result({ explanation: null })).success).toBe(true);
    expect(ResultRow.safeParse(result({ explanation })).success).toBe(true);
    expect(ResultRow.safeParse(result({ explanation: { ...explanation, rule: "x".repeat(500) } })).success).toBe(false);
  });

  it("accept the readiness report and refuse statuses the API never sends", () => {
    const site = {
      site_id: "github",
      name: "GitHub",
      explicit_id: true,
      languages: ["en"],
      known_accounts: 2,
      missing_test_accounts: 0,
      existence_signature: "structural/text signature",
      last_evaluation: "never",
      reliability_evidence: "none: no authorized live evaluation of this site",
      warnings: [],
      verification_gaps: ["fewer than 2 missing_test accounts", "no authorized live evaluation"],
      status: "unverified",
    };
    const report = {
      dataset_version: "1e9a7e213a58",
      dataset_sha256: "a".repeat(64),
      refused: false,
      live_report: null,
      live_report_ignored: null,
      totals: { total: 1, verified: 0, unverified: 1 },
      last_verified: null,
      sites: [site],
    };
    expect(DatasetReadiness.parse(report).sites[0]?.status).toBe("unverified");
    expect(DatasetReadiness.safeParse({ ...report, sites: [{ ...site, status: "certified" }] }).success).toBe(false);
  });

  it("refuse unknown verdicts and states (never coerced into another value)", () => {
    expect(ResultRow.safeParse({ ...result(), verdict: "maybe" }).success).toBe(false);
    expect(Job.safeParse({ ...job(), state: "paused" }).success).toBe(false);
  });
});

describe("scan validation", () => {
  it.each([
    ["alice", true],
    ["john.doe_99", true],
    ["https://evil.test/alice", false],
    ["www.example.com", false],
    ["a/b", false],
    ["two words", false],
    ["tab\tname", false],
    ["x".repeat(101), false],
  ])("username %j valid=%s", (name, ok) => {
    expect(ScanUsername.safeParse(name).success).toBe(ok);
  });

  it("enforces count, uniqueness, concurrency and acknowledgement", () => {
    const schema = scanSchema(5, 8);
    const base = { usernames: ["a"], categories: null, include_nsfw: false, concurrency: 4, acknowledged: true };
    expect(schema.safeParse(base).success).toBe(true);
    expect(schema.safeParse({ ...base, usernames: ["a", "b", "c", "d", "e", "f"] }).success).toBe(false);
    expect(schema.safeParse({ ...base, usernames: ["a", "a"] }).success).toBe(false);
    expect(schema.safeParse({ ...base, concurrency: 9 }).success).toBe(false);
    expect(schema.safeParse({ ...base, acknowledged: false }).success).toBe(false);
    expect(schema.safeParse({ ...base, target: "https://x" }).success).toBe(false);
  });

  it("splits lines and commas", () => {
    expect(splitUsernames(" alice\n\nbob, carol \r\n")).toEqual(["alice", "bob", "carol"]);
  });
});

describe("post-login redirect (open redirect)", () => {
  const TAB = String.fromCharCode(9);
  const NL = String.fromCharCode(10);
  const BS = String.fromCharCode(92);

  it.each([
    ["//evil.test"],
    [`/${BS}evil.test`],
    [`/${TAB}/evil.test`], // browsers strip the tab: "//evil.test"
    [`/${NL}/evil.test`],
    [`${BS}${BS}evil.test`],
    ["https://evil.test/x"],
    ["javascript:alert(1)"],
    ["evil.test"],
    [""],
    [undefined],
    [["/a", "/b"]],
  ])("refuses %j", (value) => {
    expect(safeNextPath(value)).toBe("/");
  });

  it.each([
    ["/history?state=failed", "/history?state=failed"],
    ["/jobs/0123456789abcdef0123456789abcdef/results", "/jobs/0123456789abcdef0123456789abcdef/results"],
    ["/%2F%2Fevil.test", "/%2F%2Fevil.test"], // an encoded path segment, not a host
  ])("keeps same-site path %j", (value, expected) => {
    expect(safeNextPath(value)).toBe(expected);
  });
});

describe("formatting never invents numbers", () => {
  it("percent needs a real denominator", () => {
    expect(percent(0, 0)).toBeNull();
    expect(percent(3, 0)).toBeNull();
    expect(percent(1, 3)).toBe(33);
    expect(percent(9, 3)).toBe(100);
  });

  it("duration needs a start", () => {
    expect(formatDuration(null, null, Date.now())).toBeNull();
    expect(formatDuration("2026-01-01T00:00:00Z", "2026-01-01T00:03:07Z")).toBe("3m 07s");
    expect(formatDuration("2026-01-01T00:00:00Z", null)).toBeNull(); // running, no clock given
  });
});

describe("live event reducer", () => {
  const frame = (id: number, type: string, data: unknown) =>
    JSON.stringify({ id, job_id: JOB_ID, type, timestamp: "2026-11-29T10:00:00+00:00", data });
  const start = initialLiveState(job());

  it("applies events in order and ignores replays after a reconnect", () => {
    let s = liveReducer(start, { type: "event", raw: frame(1, "job_started", payload({ completed: 0 })), now: 1 });
    s = liveReducer(s, { type: "event", raw: frame(2, "progress", payload({ completed: 3 })), now: 2 });
    const replay = liveReducer(s, { type: "event", raw: frame(1, "job_started", payload({ completed: 0 })), now: 3 });
    expect(replay.snapshot.completed).toBe(3);
    expect(replay.lastEventId).toBe(2);
  });

  it("applies resync snapshots without moving the cursor", () => {
    const s = liveReducer({ ...start, lastEventId: 7 }, {
      type: "event",
      raw: frame(7, "progress", payload({ completed: 5, resync: true })),
      now: 1,
    });
    expect(s.snapshot.completed).toBe(5);
    expect(s.lastEventId).toBe(7);
    expect(s.resyncs).toBe(1);
  });

  it("heartbeats only refresh last-seen", () => {
    const s = liveReducer(start, { type: "event", raw: frame(0, "heartbeat", {}), now: 99 });
    expect(s.snapshot).toEqual(start.snapshot);
    expect(s.lastSeenAt).toBe(99);
  });

  it("terminal events end the stream for good", () => {
    let s = liveReducer({ ...start, connection: "live" }, {
      type: "event",
      raw: frame(9, "job_interrupted", payload({ state: "interrupted", reason: "server stopped" })),
      now: 1,
    });
    expect(s.terminal).toBe("job_interrupted");
    expect(s.connection).toBe("ended");
    s = liveReducer(s, { type: "connection", connection: "reconnecting" });
    expect(s.connection).toBe("ended");
  });

  it("ignores malformed frames", () => {
    for (const raw of ["not json", JSON.stringify({ id: 1 }), frame(1, "progress", { state: "paused" })]) {
      expect(liveReducer(start, { type: "event", raw, now: 1 })).toBe(start);
    }
  });

  it("starts as ended for jobs that already finished", () => {
    expect(initialLiveState(job({ state: "completed" })).connection).toBe("ended");
  });
});
