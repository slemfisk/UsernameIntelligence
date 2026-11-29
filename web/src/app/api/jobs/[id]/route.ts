import { api } from "@/lib/server/api";
import { requireSession } from "@/lib/server/auth";
import { handler, json } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export const GET = handler(async (request: Request, ctx: { params: Promise<{ id: string }> }) => {
  await requireSession(request);
  const { id } = await ctx.params;
  return json(await api.job(id));
});
