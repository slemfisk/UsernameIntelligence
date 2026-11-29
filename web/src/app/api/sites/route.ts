import { api, SitesQuery } from "@/lib/server/api";
import { requireSession } from "@/lib/server/auth";
import { handler, json, queryObject } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export const GET = handler(async (request: Request) => {
  await requireSession(request);
  const query = SitesQuery.parse(queryObject(new URL(request.url), ["category"]));
  return json(await api.sites(query));
});
