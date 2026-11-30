import { api } from "@/lib/server/api";
import { requireSession } from "@/lib/server/auth";
import { messageFor } from "@/lib/errors";
import { capStream, MAX_RELAY_BYTES, parseLastEventId } from "@/lib/server/event-relay";
import { handler } from "@/lib/server/http";
import { isDraining, trackStream } from "@/lib/server/shutdown";
import { BffError } from "@/lib/server/upstream";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

/**
 * SSE relay. The browser's EventSource connects here (same origin, session cookie); this
 * handler opens the upstream stream with the server-side token and pipes the bytes through
 * unchanged, so event framing (id/event/data, retry) is preserved and nothing is buffered.
 *
 * - Last-Event-ID: taken from the header EventSource sends on reconnect (or ?lastEventId=),
 *   digits only, and forwarded upstream; the API replays from storage and resyncs if needed.
 * - Disconnects: when the browser goes away, request.signal aborts the upstream fetch. The
 *   API only ends that stream; the scan keeps running.
 * - Shutdown: on SIGTERM the stream ends cleanly (shutdown.ts) so the process can drain; the
 *   browser reconnects with Last-Event-ID. While draining, new streams get 503 and the page
 *   falls back to polling until the dashboard is back.
 */
export const GET = handler(async (request: Request, ctx: { params: Promise<{ id: string }> }) => {
  await requireSession(request);
  const { id } = await ctx.params;
  const lastEventId = parseLastEventId(
    request.headers.get("last-event-id") ?? new URL(request.url).searchParams.get("lastEventId"),
  );
  if (isDraining()) throw new BffError(503, "dashboard_draining", messageFor("dashboard_draining"));
  const tracked = trackStream();
  let upstream: Response;
  try {
    upstream = await api.events(id, lastEventId, AbortSignal.any([request.signal, tracked.signal]));
  } catch (e) {
    tracked.release();
    throw e;
  }
  if (!upstream.body) {
    tracked.release();
    throw new Error("upstream stream has no body");
  }
  return new Response(capStream(upstream.body, MAX_RELAY_BYTES, tracked.release), {
    headers: {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache, no-store, no-transform",
      "X-Accel-Buffering": "no",
    },
  });
});
