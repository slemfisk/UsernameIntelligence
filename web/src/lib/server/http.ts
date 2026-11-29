import "server-only";

import { ZodError } from "zod";

import { messageFor } from "@/lib/errors";
import { ConfigError } from "@/lib/server/config";
import { clientAddress, newRequestId, runWithContext } from "@/lib/server/request-context";
import { BffError } from "@/lib/server/upstream";

const NO_STORE = { "Cache-Control": "no-store" };

export function json(data: unknown, init: ResponseInit = {}): Response {
  return Response.json(data, { ...init, headers: { ...NO_STORE, ...init.headers } });
}

export function errorResponse(status: number, code: string, message: string, retryAfter?: string) {
  const headers: Record<string, string> = retryAfter ? { "Retry-After": retryAfter } : {};
  return json({ error: { code, message } }, { status, headers });
}

/** Wrap a route handler: a request ID and client address for logs and the upstream call
 * (X-Request-ID); typed errors become the shared envelope; nothing internal leaks. */
export function handler<A extends [Request, ...unknown[]]>(fn: (...args: A) => Promise<Response>) {
  return async (...args: A): Promise<Response> => {
    const requestId = newRequestId();
    let client = "unknown";
    try {
      client = clientAddress(args[0].headers);
    } catch {
      // configuration errors surface from fn() below with the proper envelope
    }
    const response = await runWithContext({ requestId, client }, () => run(fn, args));
    try {
      response.headers.set("X-Request-ID", requestId);
    } catch {
      // immutable headers (e.g. Response.redirect): the ID is still in the logs
    }
    return response;
  };
}

async function run<A extends unknown[]>(fn: (...args: A) => Promise<Response>, args: A): Promise<Response> {
  try {
    return await fn(...args);
  } catch (e) {
    if (e instanceof BffError) {
      return errorResponse(e.status === 499 ? 400 : e.status, e.code, e.message, e.retryAfter);
    }
    if (e instanceof ZodError) {
      const fields = [...new Set(e.issues.map((i) => i.path.join(".") || "body"))];
      return json(
        {
          error: {
            code: "invalid_request",
            message: messageFor("invalid_request"),
            fields: fields.slice(0, 20),
            issues: e.issues.slice(0, 20).map((i) => i.message),
          },
        },
        { status: 422 },
      );
    }
    if (e instanceof ConfigError) {
      console.error(e.message); // field names only
      return errorResponse(503, "internal_error", messageFor("internal_error"));
    }
    console.error("unhandled dashboard error:", e instanceof Error ? e.name : typeof e);
    return errorResponse(500, "internal_error", messageFor("internal_error"));
  }
}

export const MAX_JSON_BODY = 16 * 1024;

/**
 * The request's JSON body, bounded: only application/json (else 415), at most `maxBytes`
 * whether declared or streamed (else 413, without buffering the rest). Invalid JSON yields
 * `{}` so the route's schema reports it as an invalid request.
 */
export async function readJsonBody(request: Request, maxBytes = MAX_JSON_BODY): Promise<unknown> {
  const type = (request.headers.get("content-type") ?? "").split(";")[0]?.trim().toLowerCase();
  if (type !== "application/json") {
    throw new BffError(415, "unsupported_media_type", "Send the request as application/json.");
  }
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (!Number.isFinite(declared) || declared > maxBytes) {
    throw new BffError(413, "payload_too_large", "The request body is too large.");
  }
  const chunks: Uint8Array[] = [];
  let size = 0;
  const reader = request.body?.getReader();
  for (;;) {
    if (!reader) break;
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > maxBytes) {
      await reader.cancel();
      throw new BffError(413, "payload_too_large", "The request body is too large.");
    }
    chunks.push(value);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    return {};
  }
}

/** Repeated query parameters as an array, single ones as a string. */
export function queryObject(url: URL, arrays: readonly string[] = []): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const key of new Set(url.searchParams.keys())) {
    const values = url.searchParams.getAll(key);
    out[key] = arrays.includes(key) ? values : values[values.length - 1];
  }
  return out;
}
