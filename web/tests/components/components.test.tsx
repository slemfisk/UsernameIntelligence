// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { navigation, router, FakeEventSource, mockFetch } from "../support/dom";

import { JobsTable } from "@/components/history/jobs-table";
import { ResultsExplorer } from "@/components/results/results-explorer";
import { LiveJob } from "@/components/scan/live-job";
import { NewScanForm } from "@/components/scan/new-scan-form";
import { CsrfProvider } from "@/components/shared/csrf";
import { pageInfo } from "@/components/shared/pagination";
import { ErrorState, VerdictBadge } from "@/components/shared/ui";
import { VERDICTS } from "@/lib/schemas";

import { counts, job, JOB_ID, page, payload, result } from "../support/fixtures";

const CSRF = "csrf-token-from-layout";
const withCsrf = (ui: React.ReactNode) => render(<CsrfProvider token={CSRF}>{ui}</CsrfProvider>);

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  router.push.mockReset();
  router.replace.mockReset();
  navigation.search = "";
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("status labels", () => {
  it("every verdict has its own label (blocked/unknown are never 'Not found')", () => {
    render(<>{VERDICTS.map((v) => <VerdictBadge key={v} verdict={v} />)}</>);
    const labels = VERDICTS.map((v) => document.querySelector(`[data-verdict="${v}"]`)?.textContent ?? "");
    expect(new Set(labels).size).toBe(5);
    expect(document.querySelector('[data-verdict="blocked"]')?.textContent).toContain("Blocked");
    expect(document.querySelector('[data-verdict="unknown"]')?.textContent).toContain("Unknown");
  });
});

describe("error states", () => {
  it.each([
    ["api_unavailable", /unreachable/],
    ["unauthorized", /session has ended/],
    ["not_found", /Not found/],
    ["rate_limited", /Too many requests/],
    ["storage_unavailable", /storage is temporarily unavailable/],
    ["storage_full", /storage is full/],
    ["invalid_request", /not valid/],
    ["export_too_large", /export is larger/],
    ["sse_unknown_code", /request failed/],
  ])("%s shows a useful message", (code, text) => {
    render(<ErrorState code={code} />);
    expect(screen.getByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("alert")).toHaveTextContent(`code: ${code}`);
  });

  it("an expired session offers sign-in", () => {
    render(<ErrorState code="unauthorized" />);
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
  });
});

describe("jobs table (history)", () => {
  it("renders a table for wide screens and cards for phones", () => {
    const jobs = [job({ state: "interrupted", finished_at: "2026-11-29T10:03:08+00:00" }), job({ id: "f".repeat(32), state: "completed" })];
    render(<JobsTable jobs={jobs} />);
    const table = document.querySelector('[data-layout="table"]');
    const cards = document.querySelector('[data-layout="cards"]');
    expect(table?.className).toContain("hidden");
    expect(table?.className).toContain("md:block");
    expect(cards?.className).toContain("md:hidden");
    const row = within(table as HTMLElement).getAllByRole("row")[1] as HTMLElement;
    expect(row).toHaveTextContent("dashboard"); // owner from the API
    expect(row).toHaveTextContent("3m 07s"); // duration from real timestamps
    expect(row).toHaveTextContent("Interrupted");
    const exports = within(row).getAllByRole("link").filter((a) => a.hasAttribute("download"));
    expect(exports.map((a) => a.getAttribute("href"))).toEqual([
      `/api/jobs/${JOB_ID}/export?format=json`,
      `/api/jobs/${JOB_ID}/export?format=csv`,
    ]);
  });

  it("shows no duration when the job never started", () => {
    render(<JobsTable jobs={[job({ started_at: null, state: "cancelled" })]} />);
    const row = within(document.querySelector('[data-layout="table"]') as HTMLElement).getAllByRole("row")[1] as HTMLElement;
    expect(row).toHaveTextContent("—");
  });
});

describe("pagination", () => {
  it("computes ranges", () => {
    expect(pageInfo(0, 50, 0)).toMatchObject({ from: 0, to: 0, prev: null, next: null, pages: 1 });
    expect(pageInfo(50, 50, 120)).toMatchObject({ page: 2, pages: 3, from: 51, to: 100, prev: 0, next: 100 });
    expect(pageInfo(100, 50, 120)).toMatchObject({ next: null, to: 120 });
  });
});

describe("results explorer", () => {
  const rows = [
    result(),
    result({ site_id: "gitlab", site: "GitLab", verdict: "blocked", url: null, confidence: 0, confidence_level: "none" }),
    result({ site_id: "steam", site: "Steam", verdict: "unknown", url: "https://steamcommunity.com/id/alice" }),
  ];

  it("labels each verdict, links only stored URLs, and filters through the API", async () => {
    navigation.pathname = `/jobs/${JOB_ID}/results`;
    navigation.search = "verdict=blocked";
    const calls = mockFetch(() => ({ body: { ...page(rows, { total: 120, next_offset: 50 }), job_id: JOB_ID, state: "completed" } }));
    render(<ResultsExplorer job={job({ state: "completed" })} categories={["coding", "social"]} />);
    await screen.findAllByText("GitLab");
    expect(calls[0]?.url).toBe(`/api/jobs/${JOB_ID}/results?offset=0&limit=50&verdict=blocked`);

    const table = document.querySelector('[data-layout="table"]') as HTMLElement;
    const gitlab = within(table).getByText("GitLab").closest("tr") as HTMLElement;
    expect(within(gitlab).getByText("Blocked")).toBeInTheDocument();
    expect(within(gitlab).queryByText("Not found")).toBeNull();
    expect(within(gitlab).queryByRole("link")).toBeNull(); // no URL stored: no link
    const github = within(table).getByText("GitHub").closest("tr") as HTMLElement;
    const link = within(github).getByRole("link", { name: /open/ });
    expect(link).toHaveAttribute("href", "https://github.com/alice");
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");

    await userEvent.selectOptions(screen.getByLabelText("Username"), "bob");
    expect(router.replace).toHaveBeenLastCalledWith(`/jobs/${JOB_ID}/results?verdict=blocked&username=bob`, { scroll: false });

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(router.replace).toHaveBeenLastCalledWith(`/jobs/${JOB_ID}/results?verdict=blocked&offset=50`, { scroll: false });
  });

  it("explains a verdict when the API sends an explanation, and works without one", async () => {
    const explained = result({
      site_id: "steam",
      site: "Steam",
      verdict: "unknown",
      explanation: {
        rule: "redirected_elsewhere",
        decisive: [],
        conflicting: ["redirect_elsewhere"],
        uncertainty: "redirected away from the profile URL; that alone does not show the account is missing",
        affected_by_blocking: false,
        transport_error: null,
      },
    });
    mockFetch(() => ({ body: { ...page([explained, result()]), job_id: JOB_ID, state: "completed" } }));
    render(<ResultsExplorer job={job({ state: "completed" })} categories={[]} />);
    const table = (await screen.findAllByText("Steam")) && (document.querySelector('[data-layout="table"]') as HTMLElement);
    const row = within(table).getByText("Steam").closest("tr") as HTMLElement;
    expect(within(row).getByText("redirected_elsewhere")).toBeInTheDocument();
    expect(within(row).getByText(/does not show the account is missing/)).toBeInTheDocument();
    const plain = within(table).getByText("GitHub").closest("tr") as HTMLElement;
    expect(within(plain).queryByText("Rule")).toBeNull(); // pre-Phase-8 rows: no explanation
  });

  it("marks confidence as heuristic and never presents absence as proof", async () => {
    mockFetch(() => ({ body: { ...page([result()]), job_id: JOB_ID, state: "completed" } }));
    render(<ResultsExplorer job={job({ state: "completed" })} categories={[]} />);
    const table = (await screen.findAllByText("GitHub")) && (document.querySelector('[data-layout="table"]') as HTMLElement);
    const row = within(table).getByText("GitHub").closest("tr") as HTMLElement;
    expect(within(row).getByText(/\(heuristic\)/)).toBeInTheDocument();
    expect(within(row).getByTitle(/Not a probability/)).toBeInTheDocument();
    expect(screen.getByText(/never evidence of absence/)).toBeInTheDocument();
    expect(screen.getByText(/not that the person has no account anywhere/)).toBeInTheDocument();
  });

  it("shows an empty state and API errors", async () => {
    mockFetch(() => ({ status: 503, body: { error: { code: "storage_unavailable", message: "Job storage is temporarily unavailable." } } }));
    render(<ResultsExplorer job={job()} categories={[]} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("storage_unavailable");
  });
});

describe("new scan form", () => {
  const categories = [
    { category: "coding" as const, sites: 40 },
    { category: "social" as const, sites: 100 },
    { category: "xx NSFW xx" as const, sites: 39 },
  ];
  const limits = { maxUsernames: 5, maxConcurrency: 8 };

  it("refuses URLs and too many usernames, and needs the acknowledgement", async () => {
    withCsrf(<NewScanForm categories={categories} limits={limits} />);
    const submit = screen.getByRole("button", { name: "Start scan" });
    const box = screen.getByLabelText(/One per line/);
    await userEvent.type(box, "https://evil.test/alice");
    const status = document.getElementById("usernames-status") as HTMLElement;
    expect(within(status).getByText(/enter a username, not a URL/)).toBeInTheDocument();
    expect(submit).toBeDisabled();
    await userEvent.clear(box);
    fireEvent.change(box, { target: { value: "a\nb\nc\nd\ne\nf" } });
    expect(screen.getByText("6/5")).toBeInTheDocument();
    expect(submit).toBeDisabled();
    fireEvent.change(box, { target: { value: "alice\nbob" } });
    expect(submit).toBeDisabled(); // acknowledgement missing
    await userEvent.click(screen.getByRole("checkbox", { name: /lawful basis/ }));
    expect(submit).toBeEnabled();
    // summary: 2 usernames x 140 non-NSFW sites
    expect(screen.getByText("280")).toBeInTheDocument();
  });

  it("submits with the CSRF token and opens the live view", async () => {
    const calls = mockFetch(() => ({ status: 201, body: job() }));
    withCsrf(<NewScanForm categories={categories} limits={limits} />);
    fireEvent.change(screen.getByLabelText(/One per line/), { target: { value: "alice" } });
    await userEvent.click(screen.getByRole("checkbox", { name: /lawful basis/ }));
    await userEvent.click(screen.getByRole("button", { name: "Start scan" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/jobs/${JOB_ID}`));
    expect(calls[0]).toMatchObject({
      url: "/api/jobs",
      method: "POST",
      headers: { "x-csrf-token": CSRF },
      body: { usernames: ["alice"], categories: null, include_nsfw: false, concurrency: 4, acknowledged: true },
    });
  });

  it.each([
    [507, "storage_full", /storage is full/],
    [429, "too_many_active_jobs", /Too many scans/],
    [422, "no_sites", /no enabled site/],
  ])("shows API refusal %i %s", async (status, code, text) => {
    mockFetch(() => ({ status, body: { error: { code, message: code === "no_sites" ? "no enabled site matches the selected categories" : undefined } } }));
    withCsrf(<NewScanForm categories={categories} limits={limits} />);
    fireEvent.change(screen.getByLabelText(/One per line/), { target: { value: "alice" } });
    await userEvent.click(screen.getByRole("checkbox", { name: /lawful basis/ }));
    await userEvent.click(screen.getByRole("button", { name: "Start scan" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(router.push).not.toHaveBeenCalled();
  });
});

describe("live scan view", () => {
  const frame = (id: number, type: string, data: unknown) => ({ id, job_id: JOB_ID, type, timestamp: "2026-11-29T10:00:00+00:00", data });

  it("updates from the stream, survives reconnects, and stops at the final state", async () => {
    const calls = mockFetch((c) =>
      c.url.includes("/results")
        ? { body: { ...page([result()]), job_id: JOB_ID, state: "running" } }
        : { body: job({ state: "completed", finished_at: "2026-11-29T10:05:00+00:00", progress: { total: 6, completed: 6, skipped: 1, counts: counts({ found: 2, not_found: 2, blocked: 1 }) } }) },
    );
    withCsrf(<LiveJob initial={job()} />);
    const source = FakeEventSource.instances[0] as FakeEventSource;
    expect(source.url).toBe(`/api/jobs/${JOB_ID}/events`);
    act(() => source.open());
    expect(screen.getByText("Live")).toBeInTheDocument();

    const progressLine = () => (screen.getByText(/\/ 6 checks/).parentElement as HTMLElement).textContent;
    act(() => source.emit("progress", frame(3, "progress", payload({ completed: 4, counts: counts({ found: 2, unknown: 1, blocked: 1 }) }))));
    expect(progressLine()).toBe("4 / 6 checks");
    expect(screen.getByText("66%")).toBeInTheDocument();

    act(() => source.fail(false)); // network blip: the browser retries with Last-Event-ID
    expect(screen.getByText(/Reconnecting/)).toBeInTheDocument();
    act(() => source.emit("progress", frame(2, "progress", payload({ completed: 1 })))); // replay
    expect(progressLine()).toBe("4 / 6 checks"); // not rolled back

    act(() => source.emit("job_completed", frame(5, "job_completed", payload({ state: "completed", completed: 6 }))));
    expect(source.closed).toBe(true); // no reconnect loop on a finished job
    expect(FakeEventSource.instances).toHaveLength(1); // re-renders never reopen the stream
    await waitFor(() => expect(calls.some((c) => c.url === `/api/jobs/${JOB_ID}`)).toBe(true));
    expect(calls.every((c) => !c.url.includes("/cancel"))).toBe(true); // closing never cancels
  });

  it("requires confirmation before cancelling, then sends CSRF", async () => {
    const calls = mockFetch((c) => (c.url.includes("/results") ? { body: { ...page([]), job_id: JOB_ID, state: "running" } } : { status: c.method === "POST" ? 202 : 200, body: job({ cancel_requested: true }) }));
    withCsrf(<LiveJob initial={job()} />);
    await userEvent.click(screen.getByRole("button", { name: "Cancel scan" }));
    expect(calls.some((c) => c.url.includes("/cancel"))).toBe(false); // the dialog only opened
    const dialog = document.querySelector("dialog") as HTMLDialogElement;
    expect(dialog.hasAttribute("open")).toBe(true);
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel scan" }));
    await waitFor(() => expect(calls.some((c) => c.url === `/api/jobs/${JOB_ID}/cancel`)).toBe(true));
    const post = calls.find((c) => c.url.endsWith("/cancel"));
    expect(post?.method).toBe("POST");
    expect(post?.headers["x-csrf-token"]).toBe(CSRF);
  });

  it("shows interrupted jobs plainly and does not open a stream for finished ones", () => {
    mockFetch(() => ({ body: { ...page([]), job_id: JOB_ID, state: "interrupted" } }));
    withCsrf(<LiveJob initial={job({ state: "interrupted", finished_at: "2026-11-29T10:01:00+00:00" })} />);
    expect(FakeEventSource.instances).toHaveLength(0);
    expect(screen.getByText(/was interrupted/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel scan" })).toBeNull();
  });

  it("never shows a percentage without a meaningful total", () => {
    mockFetch(() => ({ body: { ...page([]), job_id: JOB_ID, state: "running" } }));
    withCsrf(<LiveJob initial={job({ progress: { total: 0, completed: 0, skipped: 0, counts: counts() } })} />);
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.queryByText(/%$/)).toBeNull();
  });

  it("falls back to status polling when the stream gives up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const calls = mockFetch((c) => (c.url.includes("/results") ? { body: { ...page([]), job_id: JOB_ID, state: "running" } } : { body: job() }));
    withCsrf(<LiveJob initial={job()} />);
    act(() => (FakeEventSource.instances[0] as FakeEventSource).fail(true));
    expect(screen.getByText(/refreshing status periodically/)).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5100);
    });
    expect(calls.some((c) => c.url === `/api/jobs/${JOB_ID}`)).toBe(true);
    vi.useRealTimers();
  });
});
