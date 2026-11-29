import { audit, sessionRef } from "@/lib/server/audit";
import { requireCsrf, requireSession, sessionCookie, setCookieHeader } from "@/lib/server/auth";
import { handler } from "@/lib/server/http";
import { sessionStore } from "@/lib/server/session-store";

export const dynamic = "force-dynamic";

export const POST = handler(async (request: Request) => {
  const session = await requireSession(request);
  await requireCsrf(request, session);
  sessionStore.revoke(session.sid); // the cookie is dead server-side even if a copy survives
  audit("auth.logout", { session: sessionRef(session.sid) });
  const response = Response.json({ ok: true }, { headers: { "Cache-Control": "no-store" } });
  response.headers.append("Set-Cookie", setCookieHeader(sessionCookie("", 0)));
  return response;
});
