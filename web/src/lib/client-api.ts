import type { z } from "zod";

import { ClientApiError, messageFor } from "@/lib/errors";

/**
 * Browser-side calls. They only ever reach this dashboard's own /api/* routes (same origin,
 * session cookie); the FastAPI token never exists in the browser. Responses are validated.
 */
export async function bff<S extends z.ZodType>(
  path: `/api/${string}`,
  schema: S,
  opts: { method?: "GET" | "POST"; body?: unknown; csrf?: string; signal?: AbortSignal } = {},
): Promise<z.infer<S>> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.csrf) headers["X-CSRF-Token"] = opts.csrf;
  let response: Response;
  try {
    response = await fetch(path, {
      method: opts.method ?? "GET",
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
      credentials: "same-origin",
      cache: "no-store",
      signal: opts.signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ClientApiError(0, "dashboard_unreachable", "The dashboard server is unreachable.");
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error =
      typeof data === "object" && data !== null && "error" in data && typeof data.error === "object"
        ? (data.error as { code?: unknown; message?: unknown; issues?: unknown })
        : {};
    const code = typeof error.code === "string" ? error.code : "internal_error";
    const issues = Array.isArray(error.issues) ? error.issues.filter((i) => typeof i === "string") : [];
    const message =
      issues.length > 0
        ? issues.join("; ")
        : typeof error.message === "string"
          ? error.message
          : messageFor(code);
    throw new ClientApiError(response.status, code, message);
  }
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    throw new ClientApiError(502, "bad_upstream_response", messageFor("bad_upstream_response"));
  }
  return parsed.data;
}
