import type { Metadata } from "next";
import Link from "next/link";

import { JobsTable } from "@/components/history/jobs-table";
import { Pagination } from "@/components/shared/pagination";
import { cx, EmptyState, ErrorState, PageHeader, Panel } from "@/components/shared/ui";
import { STATE_LABEL } from "@/lib/format";
import { JOB_STATES, type JobStateT } from "@/lib/schemas";
import { api } from "@/lib/server/api";
import { load } from "@/lib/server/load";

export const metadata: Metadata = { title: "History" };
export const dynamic = "force-dynamic";

const PAGE = 25;

export default async function HistoryPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const sp = await searchParams;
  const rawState = typeof sp.state === "string" ? sp.state : undefined;
  const state = (JOB_STATES as readonly string[]).includes(rawState ?? "") ? (rawState as JobStateT) : undefined;
  const rawOffset = Number(typeof sp.offset === "string" ? sp.offset : "0");
  const offset = Number.isSafeInteger(rawOffset) && rawOffset >= 0 ? rawOffset : 0;
  const jobs = await load(() => api.jobs({ offset, limit: PAGE, state: state ? [state] : undefined }));

  const href = (o: number, s = state) => {
    const q = new URLSearchParams();
    if (s) q.set("state", s);
    if (o) q.set("offset", String(o));
    return `/history${q.size ? `?${q.toString()}` : ""}`;
  };

  return (
    <>
      <PageHeader title="History" description="Every stored scan for this dashboard's API principal, newest first." />
      <nav aria-label="Filter by state" className="mb-3 flex flex-wrap gap-1.5">
        {[undefined, ...JOB_STATES].map((s) => (
          <Link
            key={s ?? "all"}
            href={href(0, s)}
            aria-current={s === state ? "page" : undefined}
            className={cx(
              "rounded-md border px-2.5 py-1 text-xs",
              s === state ? "border-accent/60 text-accent" : "border-ink-700 text-ink-300 hover:text-ink-100",
            )}
          >
            {s ? STATE_LABEL[s] : "All"}
          </Link>
        ))}
      </nav>
      <Panel>
        {!jobs.ok ? (
          <ErrorState code={jobs.code} message={jobs.message} />
        ) : jobs.data.items.length === 0 ? (
          <EmptyState title={state ? `No ${STATE_LABEL[state].toLowerCase()} scans` : "No scans stored"}>
            Finished scans are kept according to the API&apos;s retention policy.
          </EmptyState>
        ) : (
          <>
            <JobsTable jobs={jobs.data.items} />
            <Pagination offset={jobs.data.offset} limit={jobs.data.limit} total={jobs.data.total} hrefFor={(o) => href(o)} />
          </>
        )}
      </Panel>
    </>
  );
}
