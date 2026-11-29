/** API-shaped fixtures matching the FastAPI response models (see src/lib/schemas.ts). */
import type { JobT, ResultRowT } from "@/lib/schemas";

export const JOB_ID = "0123456789abcdef0123456789abcdef";
export const OTHER_ID = "fedcba9876543210fedcba9876543210";

export const counts = (over: Partial<JobT["progress"]["counts"]> = {}) => ({
  found: 0,
  not_found: 0,
  unknown: 0,
  blocked: 0,
  error: 0,
  ...over,
});

export function job(over: Partial<JobT> = {}): JobT {
  return {
    id: JOB_ID,
    owner: "dashboard",
    state: "running",
    created_at: "2026-11-29T10:00:00+00:00",
    started_at: "2026-11-29T10:00:01+00:00",
    finished_at: null,
    cancel_requested: false,
    failure: null,
    dataset_version: "42efc2f93b5f",
    dataset_sha256: "42efc2f93b5f8baec6aef20d80cee4e4df43e967578d6b1f4968dc9351c2a41b",
    config: { usernames: ["alice", "bob"], categories: null, include_nsfw: false, with_control: false, concurrency: 4 },
    progress: { total: 6, completed: 2, skipped: 0, counts: counts({ found: 1, not_found: 1 }) },
    ...over,
  };
}

export function result(over: Partial<ResultRowT> = {}): ResultRowT {
  return {
    site_id: "github",
    site: "GitHub",
    category: "coding",
    username: "alice",
    verdict: "found",
    reason: "status and existence signature match",
    confidence: 0.9,
    confidence_level: "high",
    evidence: [{ signal: "status_matches_e_code", effect: "supports", weight: 0.35, detail: "HTTP 200 == e_code" }],
    http_status: 200,
    url: "https://github.com/alice",
    attempts: 1,
    error_kind: null,
    started_at: "2026-11-29T10:00:02+00:00",
    finished_at: "2026-11-29T10:00:02+00:00",
    ...over,
  };
}

export function page<T>(items: T[], over: Record<string, unknown> = {}) {
  return { offset: 0, limit: 50, total: items.length, next_offset: null, items, ...over };
}

export const payload = (over: Record<string, unknown> = {}) => ({
  state: "running",
  total: 6,
  completed: 2,
  skipped: 0,
  counts: counts({ found: 1, not_found: 1 }),
  cancel_requested: false,
  ...over,
});
