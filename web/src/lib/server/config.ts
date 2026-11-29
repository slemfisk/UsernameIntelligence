import "server-only";

import { z } from "zod";

/**
 * Server-side configuration. Secrets live only in server environment variables (never
 * NEXT_PUBLIC_*), are read at request time, and never leave this module except as the
 * Authorization header on calls to the one configured API origin.
 */
const BaseUrl = z
  .string()
  .default("http://127.0.0.1:8000")
  .transform((value, ctx) => {
    try {
      const url = new URL(value);
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
        throw new Error();
      }
      if (url.pathname !== "/" || url.search || url.hash) throw new Error();
      return url.origin;
    } catch {
      ctx.addIssue({ code: "custom", message: "must be an http(s) origin without a path" });
      return z.NEVER;
    }
  });

const Schema = z.object({
  UI_API_BASE_URL: BaseUrl,
  UI_API_TOKEN: z.string().min(32).max(512),
  UI_SESSION_SECRET: z.string().min(32),
  UI_PASSWORD_HASH: z
    .string()
    .regex(/^scrypt\$\d+\$\d+\$\d+\$[A-Za-z0-9_-]+\$[A-Za-z0-9_-]+$/, "use npm run hash-password"),
  UI_MAX_USERNAMES: z.coerce.number().int().min(1).max(10).default(5),
  UI_MAX_CONCURRENCY: z.coerce.number().int().min(1).max(64).default(8),
  UI_SESSION_HOURS: z.coerce.number().min(0.25).max(24).default(8),
  /** A session unused for this long ends (server-side), whatever its absolute expiry. */
  UI_SESSION_IDLE_MINUTES: z.coerce.number().int().min(5).max(1440).default(60),
  /** Reverse proxies in front of the dashboard that overwrite/append X-Forwarded-For (0 = none). */
  UI_TRUSTED_PROXY_HOPS: z.coerce.number().int().min(0).max(5).default(0),
  UI_INSECURE_COOKIES: z.enum(["true", "false"]).default("false"),
  UI_API_TIMEOUT_MS: z.coerce.number().int().min(100).max(120_000).default(10_000),
  /** The dashboard's public origin (required unless it is only used on a loopback host). */
  UI_PUBLIC_ORIGIN: z
    .string()
    .optional()
    .transform((value, ctx) => {
      if (!value) return undefined;
      try {
        const url = new URL(value);
        if (!["http:", "https:"].includes(url.protocol) || url.pathname !== "/" || url.search) throw new Error();
        return url.origin;
      } catch {
        ctx.addIssue({ code: "custom", message: "must be an http(s) origin" });
        return z.NEVER;
      }
    }),
});

export type ServerConfig = z.infer<typeof Schema>;

export class ConfigError extends Error {
  override name = "ConfigError";
}

let cached: ServerConfig | undefined;

export function serverConfig(): ServerConfig {
  if (cached) return cached;
  const parsed = Schema.safeParse(process.env);
  if (!parsed.success) {
    // field names only: never echo values (they may be secrets)
    const fields = [...new Set(parsed.error.issues.map((i) => i.path.join(".")))].join(", ");
    throw new ConfigError(`invalid dashboard configuration: ${fields}`);
  }
  cached = parsed.data;
  return cached;
}

/** Tests change the environment between cases. */
export function resetServerConfig(): void {
  cached = undefined;
}

/** Limits the UI enforces before calling the API (the API remains authoritative). */
export function uiLimits(): { maxUsernames: number; maxConcurrency: number } {
  const c = serverConfig();
  return { maxUsernames: c.UI_MAX_USERNAMES, maxConcurrency: c.UI_MAX_CONCURRENCY };
}
