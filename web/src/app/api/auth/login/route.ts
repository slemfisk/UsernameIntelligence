import { z } from "zod";

import { messageFor } from "@/lib/errors";
import { audit, sessionRef } from "@/lib/server/audit";
import { requireSameOrigin, sessionCookie, sessionFromRequest, setCookieHeader } from "@/lib/server/auth";
import { serverConfig } from "@/lib/server/config";
import { errorResponse, handler, readJsonBody } from "@/lib/server/http";
import { verifyPassword } from "@/lib/server/password";
import { AttemptLimiter } from "@/lib/server/rate-limit";
import { requestContext } from "@/lib/server/request-context";
import { createSession } from "@/lib/server/session";
import { sessionStore } from "@/lib/server/session-store";

export const dynamic = "force-dynamic";

const Body = z.object({ password: z.string().min(1).max(1024) }).strict();
const WINDOW_MS = 15 * 60 * 1000;
// ponytail: in-process limiters, fine for the one dashboard process this deployment runs.
// Per client (see clientAddress: X-Forwarded-For only as far as UI_TRUSTED_PROXY_HOPS allows)...
const perClient = new AttemptLimiter(5, WINDOW_MS);
// ...and a global ceiling that also slows a brute force spread over many addresses. Trade-off:
// someone making 100 attempts in 15 minutes also locks the operator out for that window.
const global = new AttemptLimiter(100, WINDOW_MS);

export const POST = handler(async (request: Request) => {
  requireSameOrigin(request); // login CSRF: only this dashboard's own page may post here
  const client = requestContext()?.client ?? "unknown";
  const wait = perClient.hit(client) ?? global.hit("all");
  if (wait !== null) {
    audit("auth.login_rate_limited", { client }, "warn");
    return errorResponse(429, "login_rate_limited", messageFor("login_rate_limited"), String(wait));
  }
  const { password } = Body.parse(await readJsonBody(request, 4096));
  const config = serverConfig();
  if (!(await verifyPassword(password, config.UI_PASSWORD_HASH))) {
    audit("auth.login_failed", { client }, "warn");
    return errorResponse(401, "login_failed", messageFor("login_failed"));
  }
  perClient.reset(client);
  const previous = await sessionFromRequest(request);
  if (previous) sessionStore.revoke(previous.sid); // a new login never keeps the old session ID
  const { value, maxAge, session } = await createSession(config.UI_SESSION_SECRET, config.UI_SESSION_HOURS);
  sessionStore.create(session.sid, session.exp * 1000);
  audit("auth.login_succeeded", { client, session: sessionRef(session.sid) });
  const response = Response.json({ ok: true }, { headers: { "Cache-Control": "no-store" } });
  response.headers.append("Set-Cookie", setCookieHeader(sessionCookie(value, maxAge)));
  return response;
});
