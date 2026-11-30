/**
 * Error codes shared by the BFF and the browser, with operator-facing messages. FastAPI codes
 * pass through unchanged; BFF-only codes describe dashboard-side problems. Messages never
 * contain server internals.
 */

export type ApiErrorBody = { error: { code: string; message: string } };

const MESSAGES: Record<string, string> = {
  // dashboard session / BFF
  unauthorized: "Your dashboard session has ended. Sign in again.",
  session_expired: "Your dashboard session has ended. Sign in again.",
  csrf_failed: "This request could not be verified. Reload the page and try again.",
  forbidden: "This action is not allowed.",
  invalid_request: "The request was not valid.",
  login_failed: "Incorrect password.",
  login_rate_limited: "Too many sign-in attempts. Wait a few minutes and try again.",
  api_unavailable: "The scanning API is unreachable.",
  api_timeout: "The scanning API did not respond in time.",
  api_auth_failed: "The dashboard could not authenticate to the scanning API. Check the server configuration.",
  bad_upstream_response: "The scanning API returned an unexpected response.",
  response_too_large: "The response was larger than the dashboard allows.",
  internal_error: "Something went wrong in the dashboard.",
  // FastAPI
  not_found: "Not found.",
  rate_limited: "Too many requests to the scanning API. Wait a moment and try again.",
  storage_unavailable: "Job storage is temporarily unavailable.",
  readiness_unavailable: "Readiness is unavailable: the dataset file on the API host differs from the one the API loaded. Restart the API.",
  storage_full: "Job storage is full. New scans are refused until space is freed.",
  unavailable: "The scanning API is shutting down.",
  dashboard_draining: "The dashboard is restarting; live updates resume shortly.",
  too_many_active_jobs: "Too many scans are already running for this dashboard.",
  server_busy: "The scanning API is busy with other scans.",
  too_many_usernames: "Too many usernames for one scan.",
  concurrency_too_high: "The requested concurrency is above the API limit.",
  no_sites: "No enabled site matches the selected categories.",
  export_too_large: "This export is larger than the API allows.",
  payload_too_large: "The request was too large.",
  unsupported_media_type: "The request was not sent as JSON.",
  limit_too_high: "The requested page size is too large.",
};

/** Codes whose upstream message is specific and safe to show (validation, limits). */
const DETAILED = new Set([
  "invalid_request",
  "too_many_usernames",
  "concurrency_too_high",
  "no_sites",
  "limit_too_high",
]);

export function messageFor(code: string, upstreamMessage?: string): string {
  if (upstreamMessage && DETAILED.has(code)) return upstreamMessage;
  return MESSAGES[code] ?? "The request failed.";
}

export class ClientApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ClientApiError";
  }
}
