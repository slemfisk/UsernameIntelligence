import "server-only";

import { AsyncLocalStorage } from "node:async_hooks";
import { isIP } from "node:net";

import { serverConfig } from "@/lib/server/config";

/**
 * Per-request context for route handlers (set by `handler()` in http.ts): a request ID that is
 * sent to the API as X-Request-ID and written into every audit line, so one browser action can
 * be followed through both logs; and the client address used for rate limiting.
 */
export type RequestContext = { requestId: string; client: string };

const storage = new AsyncLocalStorage<RequestContext>();

export function newRequestId(): string {
  return crypto.randomUUID().replaceAll("-", "");
}

export function runWithContext<T>(context: RequestContext, fn: () => T): T {
  return storage.run(context, fn);
}

export function requestContext(): RequestContext | undefined {
  return storage.getStore();
}

/**
 * The client address, trusting X-Forwarded-For only as far as configured.
 *
 * Next.js passes a client-supplied X-Forwarded-For through unchanged (it only fills the header
 * in when it is missing), and route handlers can't see the TCP peer. So:
 * - UI_TRUSTED_PROXY_HOPS=0 (default, no proxy): the header is ignored and every client shares
 *   one bucket ("direct"); a forged header can't buy fresh login attempts.
 * - UI_TRUSTED_PROXY_HOPS=N: the Nth entry from the RIGHT is the client, i.e. the address the
 *   outermost of our N proxies saw. Entries further left were written by the client and are
 *   ignored. This is only sound if the dashboard can't be reached except through those proxies.
 */
export function clientAddress(headers: Headers, trustedHops = serverConfig().UI_TRUSTED_PROXY_HOPS): string {
  if (trustedHops <= 0) return "direct";
  const chain = (headers.get("x-forwarded-for") ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  const candidate = chain.length >= trustedHops ? chain[chain.length - trustedHops] : undefined;
  return candidate && isIP(candidate) ? candidate : "unknown";
}
