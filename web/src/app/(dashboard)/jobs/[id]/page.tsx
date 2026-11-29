import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { LiveJob } from "@/components/scan/live-job";
import { ErrorState, PageHeader } from "@/components/shared/ui";
import { api } from "@/lib/server/api";
import { load } from "@/lib/server/load";

export const metadata: Metadata = { title: "Scan" };
export const dynamic = "force-dynamic";

export default async function JobPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const job = await load(() => api.job(id));
  if (!job.ok && job.code === "not_found") notFound();
  return (
    <>
      <PageHeader title="Scan" description={<span className="font-mono text-xs">{id}</span>} />
      {job.ok ? <LiveJob initial={job.data} /> : <ErrorState code={job.code} message={job.message} />}
    </>
  );
}
