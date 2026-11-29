import "server-only";

/**
 * Server-side session registry, making the signed session cookie revocable.
 *
 * The cookie (session.ts) proves the session ID was issued by this dashboard; this registry
 * decides whether that ID is still alive. A session ends on logout, "sign out everywhere",
 * absolute expiry, idle timeout, or a dashboard restart (the registry lives in memory). That is
 * deliberate for a single-process, single-operator dashboard: a restart (for example after
 * rotating UI_PASSWORD_HASH or UI_SESSION_SECRET) signs everyone out.
 *
 * Kept on globalThis so every route bundle in this one process shares the same registry.
 */

type Entry = { created: number; expires: number; lastSeen: number };

const MAX_SESSIONS = 100;
const registry: Map<string, Entry> = ((globalThis as { __uiSessions?: Map<string, Entry> }).__uiSessions ??=
  new Map());

export const sessionStore = {
  create(sid: string, expiresMs: number, now = Date.now()): void {
    this.sweep(now);
    while (registry.size >= MAX_SESSIONS) {
      const oldest = registry.keys().next().value; // insertion order: the oldest login
      if (oldest === undefined) break;
      registry.delete(oldest);
    }
    registry.set(sid, { created: now, expires: expiresMs, lastSeen: now });
  },

  /** True (and refreshes last-seen) if the session is alive; ends it if it has expired. */
  touch(sid: string, idleMs: number, now = Date.now()): boolean {
    const entry = registry.get(sid);
    if (!entry) return false;
    if (now >= entry.expires || now - entry.lastSeen >= idleMs) {
      registry.delete(sid);
      return false;
    }
    entry.lastSeen = now;
    return true;
  },

  revoke(sid: string): boolean {
    return registry.delete(sid);
  },

  revokeAll(): number {
    const count = registry.size;
    registry.clear();
    return count;
  },

  size(): number {
    return registry.size;
  },

  sweep(now = Date.now()): void {
    for (const [sid, entry] of registry) if (now >= entry.expires) registry.delete(sid);
  },
};
