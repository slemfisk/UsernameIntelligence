import { api, JobsQuery, newScanSchema } from "@/lib/server/api";
import { requireCsrf, requireSession } from "@/lib/server/auth";
import { handler, json, queryObject, readJsonBody } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export const GET = handler(async (request: Request) => {
  await requireSession(request);
  const query = JobsQuery.parse(queryObject(new URL(request.url), ["state"]));
  return json(await api.jobs(query));
});

export const POST = handler(async (request: Request) => {
  const session = await requireSession(request);
  await requireCsrf(request, session);
  const scan = newScanSchema().parse(await readJsonBody(request));
  return json(await api.createJob(scan), { status: 201 });
});
