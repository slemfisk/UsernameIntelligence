import "server-only";

import { audit } from "@/lib/server/audit";

/**
 * Graceful shutdown for the dashboard process.
 *
 * Next.js's own SIGTERM handler calls server.close(): no new connections, and it waits for
 * in-flight requests to finish before exiting (exit code 143 by Next's design). Long-lived SSE
 * relays never finish on their own, so without this module the drain would wait until Docker's
 * stop timeout and then kill those connections mid-stream.
 *
 * On SIGTERM/SIGINT this module marks the process as draining and ends every open relay stream
 * cleanly. The browser's EventSource then reconnects (with Last-Event-ID) to the restarted
 * dashboard; nothing is lost, because the API keeps the events, and no scan is cancelled.
 * /api/ready answers 503 while draining.
 *
 * State lives on globalThis so every route bundle in this one process shares it.
 */

type State = { draining: boolean; installed: boolean; streams: Set<AbortController> };

const state: State = ((globalThis as { __uiShutdown?: State }).__uiShutdown ??= {
  draining: false,
  installed: false,
  streams: new Set(),
});

export function isDraining(): boolean {
  return state.draining;
}

export function openStreams(): number {
  return state.streams.size;
}

/** Register a long-lived response; its signal fires when the process starts draining. */
export function trackStream(): { signal: AbortSignal; release: () => void } {
  const controller = new AbortController();
  if (state.draining) controller.abort();
  state.streams.add(controller);
  return { signal: controller.signal, release: () => state.streams.delete(controller) };
}

export function beginDrain(signal = "SIGTERM"): void {
  if (state.draining) return;
  state.draining = true;
  const streams = [...state.streams];
  for (const controller of streams) controller.abort();
  audit("dashboard.draining", { signal, open_streams: streams.length });
}

export function installShutdownHandler(): void {
  if (state.installed) return;
  state.installed = true;
  process.once("SIGTERM", () => beginDrain("SIGTERM"));
  process.once("SIGINT", () => beginDrain("SIGINT"));
}

/** Tests only. */
export function resetShutdownState(): void {
  state.draining = false;
  state.streams.clear();
}
