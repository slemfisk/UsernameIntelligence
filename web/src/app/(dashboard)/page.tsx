import type { Metadata } from "next";
import Link from "next/link";

import { JobsTable } from "@/components/history/jobs-table";
import {
  ButtonLink,
  EmptyState,
  ErrorState,
  Mono,
  Notice,
  PageHeader,
  Panel,
  Stat,
} from "@/components/shared/ui";
import { shortHash } from "@/lib/format";
import { api } from "@/lib/server/api";
import { load } from "@/lib/server/load";

export const metadata: Metadata = { title: "Overview" };
export const dynamic = "force-dynamic";

export default async function OverviewPage() {
  // every number below comes from an API response; nothing is estimated
  const [health, total, active, completed, failed, interrupted, recent, sites] = await Promise.all([
    load(() => api.health()),
    load(() => api.countJobs()),
    load(() => api.countJobs(["pending", "running"])),
    load(() => api.countJobs(["completed"])),
    load(() => api.countJobs(["failed"])),
    load(() => api.countJobs(["interrupted"])),
    load(() => api.jobs({ offset: 0, limit: 8 })),
    load(() => api.sites({ offset: 0, limit: 1 })),
  ]);
  const readiness = await load(() => api.readiness());
  const value = (r: { ok: true; data: number } | { ok: false }) => (r.ok ? r.data : "—");

  return (
    <>
      <PageHeader
        title="Overview"
        description="Scans run by this dashboard's API principal."
        actions={<ButtonLink href="/scan" variant="primary">New scan</ButtonLink>}
      />

      {!total.ok && <div className="mb-4"><ErrorState code={total.code} message={total.message} /></div>}

      <dl className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="API" value={health.ok ? (health.data.status === "ok" ? "Online" : "Stopping") : "Offline"}
          tone={health.ok ? (health.data.status === "ok" ? "accent" : "warn") : "danger"} />
        <Stat label="Total jobs" value={value(total)} />
        <Stat label="Active" value={value(active)} hint="pending + running" tone="accent" />
        <Stat label="Completed" value={value(completed)} />
        <Stat label="Failed" value={value(failed)} tone={failed.ok && failed.data > 0 ? "danger" : "default"} />
        <Stat label="Interrupted" value={value(interrupted)} tone={interrupted.ok && interrupted.data > 0 ? "warn" : "default"} />
      </dl>

      <div className="mt-5 grid grid-cols-1 gap-5 lg:grid-cols-3">
        <Panel title="Recent scans" className="lg:col-span-2" actions={<ButtonLink href="/history">All history</ButtonLink>}>
          {!recent.ok ? (
            <ErrorState code={recent.code} message={recent.message} />
          ) : recent.data.items.length === 0 ? (
            <EmptyState title="No scans yet">Start one from New scan.</EmptyState>
          ) : (
            <JobsTable jobs={recent.data.items} showExports={false} />
          )}
        </Panel>

        <div className="space-y-5">
          <Panel title="Dataset">
            {sites.ok ? (
              <dl className="space-y-1.5 text-sm">
                <div className="flex justify-between gap-3"><dt className="text-ink-400">Version</dt><dd><Mono>{sites.data.dataset_version}</Mono></dd></div>
                <div className="flex justify-between gap-3"><dt className="text-ink-400">Checksum</dt><dd><Mono title={sites.data.dataset_sha256}>{shortHash(sites.data.dataset_sha256)}…</Mono></dd></div>
                <div className="flex justify-between gap-3"><dt className="text-ink-400">Enabled sites</dt><dd className="font-mono text-ink-100">{sites.data.total}</dd></div>
                <div className="flex justify-between gap-3">
                  <dt className="text-ink-400">Verified (live evidence)</dt>
                  <dd className="font-mono text-ink-100">
                    {readiness.ok ? `${readiness.data.totals.verified ?? 0} of ${readiness.data.totals.total ?? 0}` : "—"}
                  </dd>
                </div>
              </dl>
            ) : (
              <ErrorState code={sites.code} message={sites.message} />
            )}
          </Panel>
          <Panel title="Readiness and storage">
            <Notice tone="info">
              Per-site verification status is on the <Link href="/dataset" className="text-accent hover:underline">Dataset</Link> page;
              storage, backup and job health on <Link href="/settings" className="text-accent hover:underline">Settings</Link> (operator
              principals only). If storage fills up, new scans are refused with a clear error.
            </Notice>
          </Panel>
        </div>
      </div>
    </>
  );
}
