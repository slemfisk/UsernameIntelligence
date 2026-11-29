import { api } from "@/lib/server/api";
import { requireCsrf, requireSession } from "@/lib/server/auth";
import { handler, json } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export const POST = handler(async (request: Request, ctx: { params: Promise<{ id: string }> }) => {
  const session = await requireSession(request);
  await requireCsrf(request, session);
  const { id } = await ctx.params;
  return json(await api.cancel(id), { status: 202 });
});
