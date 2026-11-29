import { api, ResultsQuery } from "@/lib/server/api";
import { requireSession } from "@/lib/server/auth";
import { handler, json, queryObject } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export const GET = handler(async (request: Request, ctx: { params: Promise<{ id: string }> }) => {
  await requireSession(request);
  const { id } = await ctx.params;
  const query = ResultsQuery.parse(queryObject(new URL(request.url)));
  return json(await api.results(id, query));
});
