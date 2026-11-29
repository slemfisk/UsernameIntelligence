import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ResultsExplorer } from "@/components/results/results-explorer";
import { ErrorState, PageHeader, StateBadge } from "@/components/shared/ui";
import { shortId } from "@/lib/format";
import { api } from "@/lib/server/api";
import { load } from "@/lib/server/load";

export const metadata: Metadata = { title: "Results" };
export const dynamic = "force-dynamic";

export default async function ResultsPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const [job, categories] = await Promise.all([load(() => api.job(id)), load(() => api.categories())]);
  if (!job.ok && job.code === "not_found") notFound();
  if (!job.ok) return <ErrorState code={job.code} message={job.message} />;
  return (
    <>
      <PageHeader
        title="Results"
        description={
          <span className="flex items-center gap-2">
            <Link href={`/jobs/${id}`} className="font-mono text-xs text-accent hover:underline">
              {shortId(id)}
            </Link>
            <StateBadge state={job.data.state} />
          </span>
        }
      />
      <ResultsExplorer
        job={job.data}
        categories={categories.ok ? categories.data.items.map((c) => c.category) : []}
      />
    </>
  );
}
