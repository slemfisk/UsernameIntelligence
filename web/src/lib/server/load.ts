import "server-only";

import { messageFor } from "@/lib/errors";
import { ConfigError } from "@/lib/server/config";
import { BffError } from "@/lib/server/upstream";

export type Loaded<T> = { ok: true; data: T } | { ok: false; status: number; code: string; message: string };

/** Server components render error states instead of throwing; messages are the safe ones. */
export async function load<T>(fn: () => Promise<T>): Promise<Loaded<T>> {
  try {
    return { ok: true, data: await fn() };
  } catch (e) {
    if (e instanceof BffError) return { ok: false, status: e.status, code: e.code, message: e.message };
    if (e instanceof ConfigError) {
      console.error(e.message);
      return { ok: false, status: 503, code: "internal_error", message: "The dashboard is not configured." };
    }
    console.error("dashboard load failed:", e instanceof Error ? e.name : typeof e);
    return { ok: false, status: 500, code: "internal_error", message: messageFor("internal_error") };
  }
}
