import "server-only";

import type { z } from "zod";

import { messageFor } from "@/lib/errors";
import { ErrorEnvelope } from "@/lib/schemas";
import { serverConfig } from "@/lib/server/config";
import { newRequestId, requestContext } from "@/lib/server/request-context";

/**
 * The only way the dashboard talks to FastAPI.
 *
 * - Destination: always the configured API origin. Paths are built here from validated parts
 *   (no caller supplies a URL), and the final URL is re-checked against that origin.
 * - Headers: only Authorization (the server-side token), Accept, Content-Type for JSON bodies,
 *   and a validated Last-Event-ID. Nothing from the browser request is forwarded.
 * - Redirects are refused, every call has a timeout, and bodies are read with a size cap.
 */

export class BffError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly retryAfter?: string,
  ) {
    super(message);
    this.name = "BffError";
  }
}

export const JSON_LIMIT = 1024 * 1024;
export const EXPORT_LIMIT = 6 * 1024 * 1024; // the API caps exports at 5 MiB by default
const JOB_ID = /^[0-9a-f]{32}$/;

type QueryValue = string | number | boolean | readonly string[] | undefined;

export const paths = {
  health: () => "/health",
  status: () => "/api/v1/status",
  sites: () => "/api/v1/sites",
  categories: () => "/api/v1/categories",
  readiness: () => "/api/v1/datasets/readiness",
  jobs: () => "/api/v1/jobs",
  job: (id: string) => `/api/v1/jobs/${jobId(id)}`,
  cancel: (id: string) => `/api/v1/jobs/${jobId(id)}/cancel`,
  results: (id: string) => `/api/v1/jobs/${jobId(id)}/results`,
  exportFile: (id: string) => `/api/v1/jobs/${jobId(id)}/export`,
  events: (id: string) => `/api/v1/jobs/${jobId(id)}/events`,
} as const;

export function jobId(id: string): string {
  if (!JOB_ID.test(id)) throw new BffError(404, "not_found", messageFor("not_found"));
  return id;
}

export type UpstreamOptions = {
  method?: "GET" | "POST";
  query?: Record<string, QueryValue>;
  json?: unknown;
  accept?: string;
  lastEventId?: number;
  signal?: AbortSignal;
  /** Applies until response headers arrive (streams then run as long as the client stays). */
  timeoutMs?: number;
};

export function upstreamUrl(path: string, query?: Record<string, QueryValue>): URL {
  const { UI_API_BASE_URL } = serverConfig();
  const url = new URL(path, UI_API_BASE_URL);
  if (url.origin !== UI_API_BASE_URL) throw new BffError(500, "internal_error", "bad upstream path");
  for (const [name, value] of Object.entries(query ?? {})) {
    if (value === undefined) continue;
    for (const v of Array.isArray(value) ? value : [value]) url.searchParams.append(name, String(v));
  }
  return url;
}

export async function upstream(path: string, opts: UpstreamOptions = {}): Promise<Response> {
  const { UI_API_TOKEN, UI_API_TIMEOUT_MS } = serverConfig();
  const url = upstreamUrl(path, opts.query);
  const headers = new Headers({
    Authorization: `Bearer ${UI_API_TOKEN}`,
    Accept: opts.accept ?? "application/json",
  });
  if (opts.json !== undefined) headers.set("Content-Type", "application/json");
  if (opts.lastEventId !== undefined) headers.set("Last-Event-ID", String(opts.lastEventId));
  // generated here, never taken from the browser: correlates dashboard and API log lines
  headers.set("X-Request-ID", requestContext()?.requestId ?? newRequestId());

  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), opts.timeoutMs ?? UI_API_TIMEOUT_MS);
  const signal = opts.signal ? AbortSignal.any([opts.signal, timeout.signal]) : timeout.signal;
  try {
    return await fetch(url, {
      method: opts.method ?? "GET",
      headers,
      body: opts.json === undefined ? undefined : JSON.stringify(opts.json),
      signal,
      redirect: "error",
      cache: "no-store",
    });
  } catch {
    if (timeout.signal.aborted) throw new BffError(504, "api_timeout", messageFor("api_timeout"));
    if (opts.signal?.aborted) throw new BffError(499, "client_closed", "client closed the request");
    throw new BffError(502, "api_unavailable", messageFor("api_unavailable"));
  } finally {
    clearTimeout(timer); // headers arrived (or failed): the body is governed by the caller
  }
}

export async function readCapped(response: Response, maxBytes: number): Promise<Uint8Array> {
  const declared = Number(response.headers.get("content-length") ?? "0");
  if (declared > maxBytes) {
    await response.body?.cancel();
    throw new BffError(502, "response_too_large", messageFor("response_too_large"));
  }
  if (!response.body) return new Uint8Array();
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > maxBytes) {
      await reader.cancel();
      throw new BffError(502, "response_too_large", messageFor("response_too_large"));
    }
    chunks.push(value);
  }
  const out = new Uint8Array(size);
  let offset = 0;
  for (const c of chunks) {
    out.set(c, offset);
    offset += c.byteLength;
  }
  return out;
}

/** Turn a non-2xx upstream response into a BffError without leaking internals. */
export async function upstreamError(response: Response): Promise<BffError> {
  let code = "bad_upstream_response";
  let upstreamMessage: string | undefined;
  try {
    const parsed = ErrorEnvelope.safeParse(
      JSON.parse(new TextDecoder().decode(await readCapped(response, 64 * 1024))),
    );
    if (parsed.success) {
      code = parsed.data.error.code;
      upstreamMessage = parsed.data.error.message.slice(0, 300).replace(/[\u0000-\u001f]/g, " ");
    }
  } catch {
    // not an error envelope: keep the generic code
  }
  const retry = response.headers.get("retry-after");
  const retryAfter = retry && /^\d{1,6}$/.test(retry) ? retry : undefined;
  if (response.status === 401) {
    // the *dashboard's* API token was refused: a server misconfiguration, not the user's session
    return new BffError(502, "api_auth_failed", messageFor("api_auth_failed"));
  }
  // 5xx: only the API's documented operational states pass through; anything else is hidden
  const passThrough = new Set(["storage_unavailable", "storage_full", "unavailable", "readiness_unavailable"]);
  if (response.status >= 500 && !passThrough.has(code)) {
    return new BffError(502, "bad_upstream_response", messageFor("bad_upstream_response"));
  }
  return new BffError(response.status, code, messageFor(code, upstreamMessage), retryAfter);
}

export async function upstreamJson<S extends z.ZodType>(
  schema: S,
  path: string,
  opts: UpstreamOptions = {},
): Promise<z.infer<S>> {
  const response = await upstream(path, opts);
  if (!response.ok) throw await upstreamError(response);
  const bytes = await readCapped(response, JSON_LIMIT);
  let data: unknown;
  try {
    data = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    throw new BffError(502, "bad_upstream_response", messageFor("bad_upstream_response"));
  }
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    console.error("upstream response failed validation:", path.replace(/[0-9a-f]{32}/g, ":id"));
    throw new BffError(502, "bad_upstream_response", messageFor("bad_upstream_response"));
  }
  return parsed.data;
}
