import { audit, sessionRef } from "@/lib/server/audit";
import { requireCsrf, requireSession, sessionCookie, setCookieHeader } from "@/lib/server/auth";
import { handler } from "@/lib/server/http";
import { sessionStore } from "@/lib/server/session-store";

export const dynamic = "force-dynamic";

/** "Sign out everywhere": ends every dashboard session, including this one. */
export const POST = handler(async (request: Request) => {
  const session = await requireSession(request);
  await requireCsrf(request, session);
  const revoked = sessionStore.revokeAll();
  audit("auth.logout_all", { session: sessionRef(session.sid), revoked });
  const response = Response.json({ ok: true, revoked }, { headers: { "Cache-Control": "no-store" } });
  response.headers.append("Set-Cookie", setCookieHeader(sessionCookie("", 0)));
  return response;
});
