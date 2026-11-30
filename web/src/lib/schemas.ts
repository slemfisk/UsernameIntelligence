/**
 * Runtime validation for everything that crosses a trust boundary: FastAPI responses (in the
 * BFF), BFF responses and SSE payloads (in the browser). These mirror the FastAPI models in
 * `username_intel.api.schemas` / `scan.export`; unknown extra fields are tolerated so the API
 * can grow, but every field the UI reads is checked.
 */
import { z } from "zod";

// No eval: Zod 4 otherwise probes `new Function` to compile faster parsers. The CSP has no
// 'unsafe-eval', so the probe only produced violation reports before Zod fell back anyway.
z.config({ jitless: true });

export const VERDICTS = ["found", "not_found", "unknown", "blocked", "error"] as const;
export const JOB_STATES = [
  "pending",
  "running",
  "completed",
  "cancelled",
  "failed",
  "interrupted",
] as const;
export const ACTIVE_STATES = ["pending", "running"] as const;
export const CATEGORIES = [
  "archived",
  "art",
  "blog",
  "business",
  "coding",
  "dating",
  "finance",
  "gaming",
  "health",
  "hobby",
  "images",
  "misc",
  "music",
  "news",
  "political",
  "search",
  "shopping",
  "social",
  "tech",
  "video",
  "xx NSFW xx",
] as const;

export const Verdict = z.enum(VERDICTS);
export const JobState = z.enum(JOB_STATES);
export const Category = z.enum(CATEGORIES);
export const JobId = z.string().regex(/^[0-9a-f]{32}$/);

const IsoDate = z.string().refine((s) => !Number.isNaN(Date.parse(s)), "invalid timestamp");
/** Only http(s) links are ever rendered (no javascript:/data: URLs from upstream data). */
const SafeUrl = z
  .string()
  .max(2048)
  .refine((s) => {
    try {
      const u = new URL(s);
      return u.protocol === "https:" || u.protocol === "http:";
    } catch {
      return false;
    }
  }, "unsafe url");

export const Counts = z.object(
  Object.fromEntries(VERDICTS.map((v) => [v, z.number().int().nonnegative()])) as Record<
    (typeof VERDICTS)[number],
    z.ZodNumber
  >,
);

export const ReportConfig = z.object({
  usernames: z.array(z.string()),
  categories: z.array(Category).nullable(),
  include_nsfw: z.boolean(),
  with_control: z.boolean(),
  concurrency: z.number().int(),
});

export const Progress = z.object({
  total: z.number().int().nonnegative(),
  completed: z.number().int().nonnegative(),
  skipped: z.number().int().nonnegative(),
  counts: Counts,
});

export const Job = z.object({
  id: JobId,
  owner: z.string(),
  state: JobState,
  created_at: IsoDate,
  started_at: IsoDate.nullable(),
  finished_at: IsoDate.nullable(),
  cancel_requested: z.boolean(),
  failure: z.string().nullable(),
  dataset_version: z.string(),
  dataset_sha256: z.string(),
  config: ReportConfig,
  progress: Progress,
});

const Page = {
  offset: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  total: z.number().int().nonnegative(),
  next_offset: z.number().int().nullable(),
};

export const JobsPage = z.object({ ...Page, items: z.array(Job) });

export const Evidence = z.object({
  signal: z.string(),
  effect: z.string(),
  weight: z.number(),
  detail: z.string(),
});

/** Why a verdict was reached (Phase 8). Absent on results stored before it. */
export const Explanation = z.object({
  rule: z.string().max(100),
  decisive: z.array(z.string().max(100)).max(50),
  conflicting: z.array(z.string().max(100)).max(50),
  uncertainty: z.string().max(1000).nullable(),
  affected_by_blocking: z.boolean(),
  transport_error: z.string().max(100).nullable(),
});

export const ResultRow = z.object({
  site_id: z.string(),
  site: z.string(),
  category: Category,
  username: z.string(),
  verdict: Verdict,
  reason: z.string(),
  confidence: z.number().min(0).max(1),
  confidence_level: z.string(),
  evidence: z.array(Evidence),
  http_status: z.number().int().nullable(),
  url: SafeUrl.nullable(),
  attempts: z.number().int(),
  error_kind: z.string().nullable(),
  started_at: IsoDate,
  finished_at: IsoDate,
  explanation: Explanation.nullable().optional(),
});

export const ResultsPage = z.object({
  ...Page,
  job_id: JobId,
  state: JobState,
  items: z.array(ResultRow),
});

export const Site = z.object({ id: z.string(), name: z.string(), category: Category });
export const SitesPage = z.object({
  ...Page,
  dataset_version: z.string(),
  dataset_sha256: z.string(),
  items: z.array(Site),
});

export const CategoriesOut = z.object({
  dataset_version: z.string(),
  items: z.array(z.object({ category: Category, sites: z.number().int().nonnegative() })),
});

/** GET /api/v1/datasets/readiness: per-site readiness, never assumed (Phase 10). */
export const READINESS_STATUSES = ["rejected", "excluded", "needs_work", "unverified", "verified"] as const;
export const SiteReadiness = z.object({
  site_id: z.string(),
  name: z.string(),
  explicit_id: z.boolean(),
  languages: z.array(z.string()),
  known_accounts: z.number().int(),
  missing_test_accounts: z.number().int(),
  last_evaluation: z.string(),
  reliability_evidence: z.string(),
  warnings: z.array(z.string()),
  verification_gaps: z.array(z.string()),
  status: z.enum(READINESS_STATUSES),
});
export const DatasetReadiness = z.object({
  dataset_version: z.string().nullable(),
  dataset_sha256: z.string().nullable(),
  refused: z.boolean(),
  live_report: z.string().nullable(),
  live_report_ignored: z.string().nullable(),
  totals: z.record(z.string(), z.number().int()),
  last_verified: z.string().nullable(),
  sites: z.array(SiteReadiness),
});

export const Health = z.object({ status: z.enum(["ok", "shutting_down"]) });

/** GET /api/v1/status (operator principals only): global operational numbers, no usernames. */
export const OperatorStatus = z.object({
  version: z.string(),
  accepting_jobs: z.boolean(),
  uptime_seconds: z.number().int(),
  dataset: z.object({ version: z.string(), sha256: z.string(), sites: z.number().int() }),
  database: z.object({
    schema_version: z.number().int(),
    size_bytes: z.number().int(),
    wal_bytes: z.number().int(),
    free_bytes: z.number().int(),
    max_bytes: z.number().int(),
    storage_full: z.boolean(),
    storage_errors: z.number().int(),
  }),
  jobs_by_state: z.record(z.string(), z.number().int()),
  active_jobs: z.number().int(),
  sse_streams: z.number().int(),
  last_backup: z
    .object({ created_at: z.string(), size_bytes: z.number().int(), jobs: z.number().int() })
    .nullable(),
});
export type OperatorStatusT = z.infer<typeof OperatorStatus>;

export const ErrorEnvelope = z.object({
  error: z.object({ code: z.string(), message: z.string() }),
});

/** Payload of every SSE event (heartbeats and resync snapshots included). */
export const EventPayload = z.object({
  state: JobState,
  total: z.number().int().nonnegative(),
  completed: z.number().int().nonnegative(),
  skipped: z.number().int().nonnegative(),
  counts: Counts,
  cancel_requested: z.boolean(),
  resync: z.boolean().optional(),
  failure: z.string().optional(),
  reason: z.string().optional(),
  persisted: z.boolean().optional(),
});

export const EVENT_TYPES = [
  "job_started",
  "progress",
  "job_completed",
  "job_failed",
  "job_cancelled",
  "job_interrupted",
  "heartbeat",
] as const;
export const TERMINAL_EVENTS = [
  "job_completed",
  "job_failed",
  "job_cancelled",
  "job_interrupted",
] as const;

export const JobEvent = z.object({
  id: z.number().int().nonnegative(),
  job_id: JobId,
  type: z.enum(EVENT_TYPES),
  timestamp: IsoDate,
  data: z.union([EventPayload, z.object({}).strict()]), // heartbeats carry {}
});

export type VerdictT = z.infer<typeof Verdict>;
export type JobStateT = z.infer<typeof JobState>;
export type CategoryT = z.infer<typeof Category>;
export type JobT = z.infer<typeof Job>;
export type JobsPageT = z.infer<typeof JobsPage>;
export type ResultRowT = z.infer<typeof ResultRow>;
export type ResultsPageT = z.infer<typeof ResultsPage>;
export type SitesPageT = z.infer<typeof SitesPage>;
export type CategoriesOutT = z.infer<typeof CategoriesOut>;
export type HealthT = z.infer<typeof Health>;
export type EventPayloadT = z.infer<typeof EventPayload>;
export type JobEventT = z.infer<typeof JobEvent>;
export type CountsT = z.infer<typeof Counts>;

export function isTerminalState(state: JobStateT): boolean {
  return !(ACTIVE_STATES as readonly string[]).includes(state);
}
export type SiteReadinessT = z.infer<typeof SiteReadiness>;
export type DatasetReadinessT = z.infer<typeof DatasetReadiness>;
