import { serverConfig } from "@/lib/server/config";
import { isDraining } from "@/lib/server/shutdown";
import { upstream } from "@/lib/server/upstream";

export const dynamic = "force-dynamic";

let cached: { at: number; ready: boolean } | undefined;

/**
 * Readiness: the configuration is valid and the API reports itself ready. Public, so it says
 * only ready/not_ready, and the answer is cached for 5 s so polling it can't hammer the API.
 */
export async function GET(): Promise<Response> {
  if (isDraining()) {
    return Response.json({ status: "not_ready" }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
  const now = Date.now();
  if (!cached || now - cached.at > 5000) {
    let ready = false;
    try {
      serverConfig();
      const response = await upstream("/health/ready", { timeoutMs: 3000 });
      await response.body?.cancel();
      ready = response.ok;
    } catch {
      ready = false;
    }
    cached = { at: now, ready };
  }
  return Response.json(
    { status: cached.ready ? "ready" : "not_ready" },
    { status: cached.ready ? 200 : 503, headers: { "Cache-Control": "no-store" } },
  );
}
