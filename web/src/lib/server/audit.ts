import "server-only";

import { createHash } from "node:crypto";
import { EOL } from "node:os";

import { requestContext } from "@/lib/server/request-context";

/**
 * Structured audit events: one JSON object per line on stdout.
 *
 * Never logged: passwords, the API token, session cookies or IDs (only a short one-way hash of a
 * session ID), raw headers, request or response bodies, searched usernames. Untrusted strings
 * are length-limited and their control/line-separator characters escaped, so they can't forge
 * log lines (JSON.stringify already escapes CR/LF; U+2028/9 and other controls are handled here).
 */

type Field = string | number | boolean | null | undefined;

const CONTROL = /[\p{Cc}\p{Zl}\p{Zp}]/gu;

export function cleanText(value: string, limit = 200): string {
  const text = value.length > limit ? `${value.slice(0, limit)}...` : value;
  return text.replace(CONTROL, (c) => `<${c.codePointAt(0)?.toString(16).padStart(2, "0")}>`);
}

/** A stable, non-reversible reference to a session for correlating its log lines. */
export function sessionRef(sid: string): string {
  return createHash("sha256").update(`ui-session:${sid}`).digest("hex").slice(0, 12);
}

export function audit(event: string, fields: Record<string, Field> = {}, level: "info" | "warn" = "info"): void {
  const entry: Record<string, Field> = { ts: new Date().toISOString(), level, logger: "dashboard.audit", event };
  for (const [key, value] of Object.entries(fields)) {
    entry[key] = typeof value === "string" ? cleanText(value) : value;
  }
  const context = requestContext();
  if (context) {
    entry.request_id = context.requestId;
    entry.client ??= context.client;
  }
  process.stdout.write(JSON.stringify(entry) + EOL);
}

const lastLogged = new Map<string, number>();

/** For events an attacker can trigger at will (CSRF rejections): at most once a minute per key. */
export function auditThrottled(event: string, key: string, fields: Record<string, Field> = {}): void {
  const now = Date.now();
  const id = `${event}:${key}`;
  if (now - (lastLogged.get(id) ?? 0) < 60_000) return;
  if (lastLogged.size >= 10_000) lastLogged.clear();
  lastLogged.set(id, now);
  audit(event, fields, "warn");
}
