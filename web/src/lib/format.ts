import type { CountsT, JobStateT, VerdictT } from "@/lib/schemas";

export const VERDICT_LABEL: Record<VerdictT, string> = {
  found: "Found",
  not_found: "Not found",
  unknown: "Unknown",
  blocked: "Blocked",
  error: "Error",
};

export const STATE_LABEL: Record<JobStateT, string> = {
  pending: "Pending",
  running: "Running",
  completed: "Completed",
  cancelled: "Cancelled",
  failed: "Failed",
  interrupted: "Interrupted",
};

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toISOString().replace("T", " ").slice(0, 19) + " UTC";
}

/** "3m 07s"; null when either end is unknown (never guessed). */
export function formatDuration(
  startIso: string | null,
  endIso: string | null,
  now?: number,
): string | null {
  if (!startIso) return null;
  const end = endIso ? Date.parse(endIso) : now;
  if (end === undefined) return null;
  const seconds = Math.max(0, Math.round((end - Date.parse(startIso)) / 1000));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

/** Whole percent, or null when there is no meaningful denominator. */
export function percent(completed: number, total: number): number | null {
  if (!Number.isFinite(total) || total <= 0) return null;
  return Math.min(100, Math.floor((completed / total) * 100));
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}

export function shortHash(sha: string): string {
  return sha.slice(0, 12);
}

export function totalResults(counts: CountsT): number {
  return Object.values(counts).reduce((a, b) => a + b, 0);
}
