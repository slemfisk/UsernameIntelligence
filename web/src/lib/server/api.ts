import "server-only";

import { z } from "zod";

import {
  CATEGORIES,
  CategoriesOut,
  DatasetReadiness,
  type CategoryT,
  Health,
  OperatorStatus,
  type HealthT,
  Job,
  JOB_STATES,
  type JobStateT,
  JobsPage,
  ResultsPage,
  SitesPage,
  VERDICTS,
  type VerdictT,
} from "@/lib/schemas";
import { uiLimits } from "@/lib/server/config";
import {
  BffError,
  EXPORT_LIMIT,
  paths,
  readCapped,
  upstream,
  upstreamError,
  upstreamJson,
} from "@/lib/server/upstream";
import { type ScanInput, scanSchema } from "@/lib/validation";

/**
 * Typed calls to the existing FastAPI endpoints, shared by server components and route
 * handlers. Every input is validated here, before anything is sent upstream.
 */

const PageQuery = z.object({
  offset: z.coerce.number().int().min(0).max(1_000_000).default(0),
  limit: z.coerce.number().int().min(1).max(200).default(50),
});

export const JobsQuery = PageQuery.extend({
  state: z.array(z.enum(JOB_STATES)).max(JOB_STATES.length).optional(),
});
export const ResultsQuery = PageQuery.extend({
  verdict: z.enum(VERDICTS).optional(),
  username: z.string().min(1).max(200).optional(),
  site_id: z.string().regex(/^[a-z0-9][a-z0-9-]{0,127}$/).optional(),
  category: z.enum(CATEGORIES).optional(),
});
export const SitesQuery = PageQuery.extend({
  category: z.array(z.enum(CATEGORIES)).max(CATEGORIES.length).optional(),
  include_nsfw: z
    .enum(["true", "false"])
    .transform((v) => v === "true")
    .optional(),
});

export function newScanSchema() {
  const { maxUsernames, maxConcurrency } = uiLimits();
  return scanSchema(maxUsernames, maxConcurrency);
}

export type NewScan = ScanInput;

export const api = {
  health: async (): Promise<HealthT> => {
    const response = await upstream(paths.health());
    // 503 {"status":"shutting_down"} is a valid health answer, not an error
    if (response.status === 503 || response.ok) {
      const parsed = Health.safeParse(JSON.parse(new TextDecoder().decode(await readCapped(response, 4096))));
      if (parsed.success) return parsed.data;
    }
    throw await upstreamError(response);
  },
  /** Operator diagnostics; 403 unless the dashboard's API key is an operator principal. */
  status: () => upstreamJson(OperatorStatus, paths.status()),
  categories: () => upstreamJson(CategoriesOut, paths.categories()),
  readiness: () => upstreamJson(DatasetReadiness, paths.readiness()),
  sites: (q: z.infer<typeof SitesQuery>) => upstreamJson(SitesPage, paths.sites(), { query: q }),
  jobs: (q: z.infer<typeof JobsQuery>) => upstreamJson(JobsPage, paths.jobs(), { query: q }),
  countJobs: async (state?: readonly JobStateT[]): Promise<number> =>
    (await upstreamJson(JobsPage, paths.jobs(), { query: { limit: 1, state } })).total,
  job: (id: string) => upstreamJson(Job, paths.job(id)),
  createJob: (scan: NewScan) =>
    upstreamJson(Job, paths.jobs(), {
      method: "POST",
      json: {
        usernames: scan.usernames,
        categories: scan.categories,
        include_nsfw: scan.include_nsfw,
        concurrency: scan.concurrency,
      },
    }),
  cancel: (id: string) => upstreamJson(Job, paths.cancel(id), { method: "POST" }),
  results: (id: string, q: z.infer<typeof ResultsQuery>) =>
    upstreamJson(ResultsPage, paths.results(id), { query: q }),
  exportFile: async (
    id: string,
    format: "json" | "csv",
  ): Promise<{ body: Uint8Array; contentType: string; filename: string }> => {
    const response = await upstream(paths.exportFile(id), {
      query: { format },
      accept: format === "csv" ? "text/csv" : "application/json",
    });
    if (!response.ok) throw await upstreamError(response);
    const body = await readCapped(response, EXPORT_LIMIT);
    return {
      body,
      contentType: format === "csv" ? "text/csv; charset=utf-8" : "application/json",
      filename: `scan-${id}.${format}`, // built here from a validated ID, not copied upstream
    };
  },
  events: async (id: string, lastEventId: number | undefined, signal: AbortSignal): Promise<Response> => {
    const response = await upstream(paths.events(id), {
      accept: "text/event-stream",
      lastEventId,
      signal,
    });
    if (!response.ok) throw await upstreamError(response);
    if (!(response.headers.get("content-type") ?? "").startsWith("text/event-stream")) {
      await response.body?.cancel();
      throw new BffError(502, "bad_upstream_response", "unexpected event stream");
    }
    return response;
  },
};

export type CategoryCount = { category: CategoryT; sites: number };
export type { VerdictT };
