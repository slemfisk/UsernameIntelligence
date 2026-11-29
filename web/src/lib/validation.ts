import { z } from "zod";

import { CATEGORIES } from "@/lib/schemas";

/**
 * Scan input rules shared by the form (instant feedback) and the BFF (enforcement). The API
 * applies its own, authoritative validation after these.
 */

/** A username: never a URL, a path, or anything that could name a destination. */
export const ScanUsername = z
  .string()
  .trim()
  .min(1, "empty username")
  .max(100, "usernames are at most 100 characters")
  .refine((s) => !/[\s\u0000-\u001f\u007f]/.test(s), "no spaces or control characters")
  .refine((s) => !/:\/\/|^www\.|\//i.test(s), "enter a username, not a URL or path");

export function scanSchema(maxUsernames: number, maxConcurrency: number) {
  return z
    .object({
      usernames: z
        .array(ScanUsername)
        .min(1, "enter at least one username")
        .max(maxUsernames, `at most ${maxUsernames} usernames`)
        .refine((names) => new Set(names).size === names.length, "usernames must be unique"),
      categories: z.array(z.enum(CATEGORIES)).max(CATEGORIES.length).nullable().default(null),
      include_nsfw: z.boolean().default(false),
      concurrency: z.number().int().min(1).max(maxConcurrency),
      acknowledged: z.literal(true, { error: "confirm the acceptable-use statement" }),
    })
    .strict();
}

export type ScanInput = z.infer<ReturnType<typeof scanSchema>>;

export function splitUsernames(text: string): string[] {
  return text
    .split(/[\r\n,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

const SAME_SITE = "http://same-site.invalid";

/**
 * Where to go after signing in: a path on this site, never another origin. Parsed with the
 * WHATWG URL parser, which normalizes exactly like the browser that follows the redirect (it
 * strips tabs/newlines and treats backslashes as slashes), so "/\t/evil.test" or "/\evil.test"
 * can't become "//evil.test" after the check.
 */
export function safeNextPath(value: unknown): string {
  if (typeof value !== "string" || !value.startsWith("/") || value.length > 2048) return "/";
  try {
    const url = new URL(value, SAME_SITE);
    return url.origin === SAME_SITE ? `${url.pathname}${url.search}${url.hash}` : "/";
  } catch {
    return "/";
  }
}
