export const dynamic = "force-dynamic";

/** Liveness for container health checks: the process serves requests. Public, no details. */
export function GET(): Response {
  return Response.json({ status: "ok" }, { headers: { "Cache-Control": "no-store" } });
}
