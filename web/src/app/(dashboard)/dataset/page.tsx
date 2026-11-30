import type { Metadata } from "next";

import { cx, ErrorState, Mono, Notice, PageHeader, Panel, Stat } from "@/components/shared/ui";
import { READINESS_STATUSES, type SiteReadinessT } from "@/lib/schemas";
import { api } from "@/lib/server/api";
import { load } from "@/lib/server/load";

export const metadata: Metadata = { title: "Dataset readiness" };
export const dynamic = "force-dynamic";

const STATUS_LABEL: Record<SiteReadinessT["status"], string> = {
  rejected: "Rejected",
  excluded: "Excluded",
  needs_work: "Needs work",
  unverified: "Unverified",
  verified: "Verified",
};
const STATUS_TONE: Record<SiteReadinessT["status"], string> = {
  rejected: "border-danger/50 text-danger",
  excluded: "border-ink-600 text-ink-300",
  needs_work: "border-warn/50 text-warn",
  unverified: "border-ink-500 text-ink-200",
  verified: "border-accent/50 text-accent",
};
const GAPS: [string, string][] = [
  ["missing_explicit_id", "No explicit site ID"],
  ["missing_languages", "No declared languages"],
  ["missing_not_found_definition", "No not-found definition"],
  ["weak_detection_definition", "Weak detection definition"],
  ["fewer_than_2_missing_test_accounts", "Fewer than 2 missing-test accounts"],
  ["url_policy_failures", "Excluded by URL policy"],
  ["regex_policy_failures", "Unsafe username regex"],
  ["missing_live_evidence", "No live evaluation"],
];

function StatusBadge({ status }: { status: SiteReadinessT["status"] }) {
  return (
    <span className={cx("inline-flex whitespace-nowrap rounded border px-1.5 py-0.5 text-xs font-medium", STATUS_TONE[status])} data-readiness={status}>
      {STATUS_LABEL[status]}
    </span>
  );
}

export default async function DatasetPage() {
  const readiness = await load(() => api.readiness());

  return (
    <>
      <PageHeader
        title="Dataset readiness"
        description="Computed by the API from the loaded dataset and, if configured, one authorized live evaluation report. Nothing in the dataset can raise a status by itself."
      />
      {!readiness.ok ? (
        <ErrorState code={readiness.code} message={readiness.message} />
      ) : readiness.data.refused ? (
        <Notice>The dataset fails validation: no site is usable. Run <Mono>username-intel dataset audit</Mono>.</Notice>
      ) : (
        <div className="space-y-5">
          <Notice tone="info">
            Only <strong>verified</strong> sites have live evidence that they answer correctly. Results from every other
            site rest on the site definition alone and on synthetic tests, which say nothing about how the real site
            behaves today. A verified status describes past behaviour, not a guarantee.
          </Notice>

          <dl className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            <Stat label="Sites" value={readiness.data.totals.total ?? 0} hint={`${readiness.data.totals.enabled ?? 0} enabled`} />
            {READINESS_STATUSES.map((s) => (
              <Stat
                key={s}
                label={STATUS_LABEL[s]}
                value={readiness.data.totals[s] ?? 0}
                tone={s === "verified" ? "accent" : s === "rejected" ? "danger" : s === "needs_work" ? "warn" : "default"}
              />
            ))}
          </dl>

          <div className="grid gap-5 lg:grid-cols-3">
            <Panel title="Evidence">
              <dl className="space-y-1.5 text-sm">
                <div className="flex justify-between gap-3"><dt className="text-ink-400">Dataset</dt><dd><Mono title={readiness.data.dataset_sha256 ?? ""}>{readiness.data.dataset_version ?? "—"}</Mono></dd></div>
                <div className="flex justify-between gap-3">
                  <dt className="text-ink-400">Live evaluation</dt>
                  <dd className={readiness.data.live_report ? "text-ink-100" : "text-warn"}>{readiness.data.live_report ?? "None"}</dd>
                </div>
                <div className="flex justify-between gap-3"><dt className="text-ink-400">Self-reported last verified</dt><dd className="text-ink-300">{readiness.data.last_verified ?? "—"}</dd></div>
              </dl>
              {readiness.data.live_report_ignored && (
                <p className="mt-2 text-xs text-warn">Live report not used: {readiness.data.live_report_ignored}</p>
              )}
            </Panel>
            <Panel title="Gaps" className="lg:col-span-2">
              <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                {GAPS.map(([key, label]) => (
                  <div key={key} className="flex justify-between gap-3">
                    <dt className="text-ink-400">{label}</dt>
                    <dd className={cx("font-mono", (readiness.data.totals[key] ?? 0) > 0 ? "text-warn" : "text-ink-200")}>{readiness.data.totals[key] ?? 0}</dd>
                  </div>
                ))}
              </dl>
            </Panel>
          </div>

          <Panel title="Sites">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <caption className="sr-only">Readiness per site</caption>
                <thead className="text-xs text-ink-400">
                  <tr>
                    <th scope="col" className="py-2 pr-3 font-medium">Site</th>
                    <th scope="col" className="py-2 pr-3 font-medium">Status</th>
                    <th scope="col" className="py-2 pr-3 font-medium">Test accounts</th>
                    <th scope="col" className="py-2 pr-3 font-medium">Live evidence</th>
                    <th scope="col" className="py-2 font-medium">Still missing for verified</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-ink-800">
                  {readiness.data.sites.map((s) => (
                    <tr key={s.site_id} className="align-top">
                      <td className="py-2 pr-3"><span className="text-ink-100">{s.name}</span> <Mono>{s.site_id}</Mono></td>
                      <td className="py-2 pr-3"><StatusBadge status={s.status} /></td>
                      <td className="py-2 pr-3 font-mono text-xs text-ink-200">{s.known_accounts} existing / {s.missing_test_accounts} missing</td>
                      <td className="py-2 pr-3 text-xs text-ink-300">{s.reliability_evidence}</td>
                      <td className="py-2 text-xs text-ink-300">
                        {s.verification_gaps.length === 0 ? "—" : s.verification_gaps.join("; ")}
                        {s.warnings.filter((w) => !w.startsWith("info:")).length > 0 && (
                          <span className="block text-warn">{s.warnings.filter((w) => !w.startsWith("info:")).join("; ")}</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </div>
      )}
    </>
  );
}
