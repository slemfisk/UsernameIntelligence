import { z } from "zod";

import { api } from "@/lib/server/api";
import { requireSession } from "@/lib/server/auth";
import { handler } from "@/lib/server/http";

export const dynamic = "force-dynamic";

const Format = z.enum(["json", "csv"]).default("json");

export const GET = handler(async (request: Request, ctx: { params: Promise<{ id: string }> }) => {
  await requireSession(request);
  const { id } = await ctx.params;
  const format = Format.parse(new URL(request.url).searchParams.get("format") ?? undefined);
  const file = await api.exportFile(id, format);
  return new Response(file.body as Uint8Array<ArrayBuffer>, {
    headers: {
      "Content-Type": file.contentType,
      "Content-Disposition": `attachment; filename="${file.filename}"`,
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
});
