import Link from "next/link";

import { Mono, StateBadge } from "@/components/shared/ui";
import { formatDateTime, formatDuration, shortId } from "@/lib/format";
import type { JobT } from "@/lib/schemas";

function Counts({ job }: { job: JobT }) {
  const c = job.progress.counts;
  return (
    <span className="whitespace-nowrap font-mono text-xs">
      <span className="text-accent" title="found">
        {c.found}
      </span>
      <span className="text-ink-400"> found · </span>
      <span className="text-ink-200" title="checks completed of planned">
        {job.progress.completed}/{job.progress.total}
      </span>
      {c.blocked + c.unknown + c.error > 0 && (
        <span className="text-warn" title="blocked + unknown + error">
          {" "}
          · {c.blocked + c.unknown + c.error} unresolved
        </span>
      )}
    </span>
  );
}

function Exports({ job }: { job: JobT }) {
  return (
    <span className="flex gap-3 text-xs">
      {(["json", "csv"] as const).map((f) => (
        <a key={f} href={`/api/jobs/${job.id}/export?format=${f}`} download className="text-accent hover:underline" aria-label={`Export ${f.toUpperCase()}`}>
          {f.toUpperCase()}
        </a>
      ))}
    </span>
  );
}

/** Table on md+ screens, stacked cards on phones. */
export function JobsTable({ jobs, showExports = true }: { jobs: JobT[]; showExports?: boolean }) {
  return (
    <>
      <div className="hidden overflow-x-auto md:block" data-layout="table">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-ink-700 text-xs uppercase tracking-wide text-ink-400">
            <tr>
              <th scope="col" className="py-2 pr-3 font-medium">Job</th>
              <th scope="col" className="py-2 pr-3 font-medium">Owner</th>
              <th scope="col" className="py-2 pr-3 font-medium">Created</th>
              <th scope="col" className="py-2 pr-3 font-medium">Duration</th>
              <th scope="col" className="py-2 pr-3 font-medium">State</th>
              <th scope="col" className="py-2 pr-3 font-medium">Results</th>
              <th scope="col" className="py-2 pr-3 font-medium">Dataset</th>
              {showExports && <th scope="col" className="py-2 font-medium">Export</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-ink-800">
            {jobs.map((job) => (
              <tr key={job.id} className="hover:bg-ink-850">
                <td className="py-2 pr-3">
                  <Link href={`/jobs/${job.id}`} className="font-mono text-xs text-accent hover:underline" title={job.id}>
                    {shortId(job.id)}
                  </Link>
                  <div className="max-w-48 truncate text-xs text-ink-400" title={job.config.usernames.join(", ")}>
                    {job.config.usernames.join(", ")}
                  </div>
                </td>
                <td className="py-2 pr-3"><Mono>{job.owner}</Mono></td>
                <td className="py-2 pr-3 whitespace-nowrap text-xs text-ink-300">{formatDateTime(job.created_at)}</td>
                <td className="py-2 pr-3 text-xs text-ink-300">
                  {formatDuration(job.started_at, job.finished_at) ?? "—"}
                </td>
                <td className="py-2 pr-3"><StateBadge state={job.state} /></td>
                <td className="py-2 pr-3"><Counts job={job} /></td>
                <td className="py-2 pr-3"><Mono title={job.dataset_sha256}>{job.dataset_version}</Mono></td>
                {showExports && <td className="py-2"><Exports job={job} /></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <ul className="space-y-2 md:hidden" data-layout="cards">
        {jobs.map((job) => (
          <li key={job.id} className="rounded-lg border border-ink-700 bg-ink-850 p-3">
            <div className="flex items-center justify-between gap-2">
              <Link href={`/jobs/${job.id}`} className="font-mono text-sm text-accent" title={job.id}>
                {shortId(job.id)}
              </Link>
              <StateBadge state={job.state} />
            </div>
            <p className="mt-1 truncate text-xs text-ink-300">{job.config.usernames.join(", ")}</p>
            <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
              <dt className="text-ink-400">Created</dt>
              <dd className="text-ink-200">{formatDateTime(job.created_at)}</dd>
              <dt className="text-ink-400">Duration</dt>
              <dd className="text-ink-200">{formatDuration(job.started_at, job.finished_at) ?? "—"}</dd>
              <dt className="text-ink-400">Owner</dt>
              <dd><Mono>{job.owner}</Mono></dd>
              <dt className="text-ink-400">Dataset</dt>
              <dd><Mono>{job.dataset_version}</Mono></dd>
            </dl>
            <div className="mt-2 flex items-center justify-between gap-2">
              <Counts job={job} />
              {showExports && <Exports job={job} />}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
