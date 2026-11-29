import { api } from "@/lib/server/api";
import { requireSession } from "@/lib/server/auth";
import { handler, json } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export const GET = handler(async (request: Request) => {
  await requireSession(request);
  return json(await api.categories());
});
