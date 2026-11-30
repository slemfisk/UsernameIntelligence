"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ConfirmDialog } from "@/components/shared/confirm-dialog";
import { useCsrf } from "@/components/shared/csrf";
import {
  ButtonLink,
  buttonClass,
  cx,
  ErrorState,
  Mono,
  Notice,
  Panel,
  StateBadge,
  Stat,
  VerdictBadge,
} from "@/components/shared/ui";
import { useJob } from "@/hooks/use-job";
import { type Connection, useJobEvents } from "@/hooks/use-job-events";
import { useResults } from "@/hooks/use-results";
import { bff } from "@/lib/client-api";
import { ClientApiError } from "@/lib/errors";
import { formatDateTime, formatDuration, percent, VERDICT_LABEL } from "@/lib/format";
import { isTerminalState, Job, type JobT, VERDICTS } from "@/lib/schemas";

const CONNECTION_TEXT: Record<Connection, string> = {
  idle: "Not connected",
  connecting: "Connecting…",
  live: "Live",
  reconnecting: "Reconnecting… (progress resumes where it left off)",
  ended: "Stream closed: final state received",
  failed: "Live updates unavailable; refreshing status periodically",
};

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

export function LiveJob({ initial }: { initial: JobT }) {
  const csrf = useCsrf();
  const live = useJobEvents(initial, { enabled: !isTerminalState(initial.state) });
  const streamDown = live.connection === "failed" || live.connection === "reconnecting";
  const { job, error: jobError, refresh } = useJob(initial, { pollMs: streamDown ? 5000 : undefined });
  const [confirming, setConfirming] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<ClientApiError | null>(null);

  // once the stream reports a final state, fetch the REST view for final timestamps
  useEffect(() => {
    if (live.terminal) void refresh();
  }, [live.terminal, refresh]);

  // prefer whichever source knows more: the stream while live, REST otherwise
  const snapshot =
    live.lastEventId > 0 || live.resyncs > 0
      ? live.snapshot
      : {
          state: job.state,
          total: job.progress.total,
          completed: job.progress.completed,
          skipped: job.progress.skipped,
          counts: job.progress.counts,
          cancel_requested: job.cancel_requested,
        };
  const state = isTerminalState(job.state) ? job.state : snapshot.state;
  const terminal = isTerminalState(state);
  const now = useNow(!terminal);
  const pct = percent(snapshot.completed, snapshot.total);
  const elapsed = formatDuration(job.started_at, terminal ? job.finished_at : null, terminal ? undefined : now);
  const found = snapshot.counts.found;
  const foundResults = useResults(job.id, { verdict: "found", offset: 0, limit: 50 }, found);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <StateBadge state={state} />
        <span className={cx("text-xs", live.connection === "live" ? "text-accent" : "text-ink-400")} aria-live="polite">
          {terminal ? "Finished" : CONNECTION_TEXT[live.connection]}
        </span>
        <div className="ml-auto flex flex-wrap gap-2">
          <ButtonLink href={`/jobs/${job.id}/results`}>Explore results</ButtonLink>
          {(["json", "csv"] as const).map((f) => (
            <ButtonLink key={f} href={`/api/jobs/${job.id}/export?format=${f}`} download>
              Export {f.toUpperCase()}
            </ButtonLink>
          ))}
          {!terminal && (
            <button
              type="button"
              className={buttonClass.danger}
              disabled={snapshot.cancel_requested || cancelling}
              onClick={() => setConfirming(true)}
            >
              {snapshot.cancel_requested ? "Cancel requested" : "Cancel scan"}
            </button>
          )}
        </div>
      </div>

      {state === "interrupted" && (
        <Notice>
          This scan was interrupted: the API stopped before it finished. Results saved up to that point
          are kept; the scan was not restarted.
        </Notice>
      )}
      {state === "failed" && <ErrorState code="internal_error" message="This scan failed in the API. Saved results are kept." />}
      {jobError && <ErrorState code={jobError.code} message={jobError.message} />}
      {cancelError && <ErrorState code={cancelError.code} message={cancelError.message} />}

      <Panel title="Progress">
        <div className="mb-3 flex flex-wrap items-baseline gap-x-6 gap-y-1 text-sm">
          <span>
            <span className="font-mono text-lg text-ink-100">{snapshot.completed}</span>
            <span className="text-ink-400"> / {snapshot.total} checks</span>
          </span>
          {pct !== null && <span className="font-mono text-accent">{pct}%</span>}
          <span className="text-ink-400">Started <span className="text-ink-200">{formatDateTime(job.started_at)}</span></span>
          {elapsed && <span className="text-ink-400">Elapsed <span className="font-mono text-ink-200">{elapsed}</span></span>}
        </div>
        {pct !== null && (
          <div
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={snapshot.total}
            aria-valuenow={snapshot.completed}
            aria-label="Checks completed"
            className="h-1.5 overflow-hidden rounded bg-ink-800"
          >
            <div className="h-full bg-accent transition-[width]" style={{ width: `${pct}%` }} />
          </div>
        )}
        <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          {VERDICTS.map((v) => (
            <Stat
              key={v}
              label={VERDICT_LABEL[v]}
              value={snapshot.counts[v]}
              tone={v === "found" ? "accent" : v === "error" ? "danger" : v === "unknown" || v === "blocked" ? "warn" : "default"}
            />
          ))}
          <Stat label="Skipped" value={snapshot.skipped} hint="cannot exist on that site" />
        </dl>
        <p className="mt-3 text-xs text-ink-400">
          Unknown and blocked are not “not found”: the site gave no reliable answer.
        </p>
      </Panel>

      <Panel title={`Found (${found})`} actions={<Link href={`/jobs/${job.id}/results?verdict=found`} className="text-xs text-accent">All found</Link>}>
        {found === 0 ? (
          <p className="text-sm text-ink-400">No matches yet.</p>
        ) : foundResults.error ? (
          <ErrorState code={foundResults.error.code} message={foundResults.error.message} />
        ) : (
          <ul className="divide-y divide-ink-800">
            {(foundResults.page?.items ?? []).map((r) => (
              <li key={`${r.username}/${r.site_id}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5 text-sm">
                <VerdictBadge verdict={r.verdict} />
                <span className="text-ink-100">{r.site}</span>
                <Mono>{r.username}</Mono>
                <span className="text-xs text-ink-400" title="Heuristic evidence strength, not a probability">confidence {r.confidence.toFixed(2)} ({r.confidence_level}, heuristic)</span>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-2 text-xs text-ink-400">A found username is a lead to verify, not proof of who owns the account.</p>
      </Panel>

      <Panel title="Configuration">
        <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-2">
          <div className="flex justify-between gap-3"><dt className="text-ink-400">Usernames</dt><dd><Mono>{job.config.usernames.join(", ")}</Mono></dd></div>
          <div className="flex justify-between gap-3"><dt className="text-ink-400">Categories</dt><dd className="text-ink-200">{job.config.categories?.join(", ") ?? "all"}{job.config.include_nsfw ? " + NSFW" : ""}</dd></div>
          <div className="flex justify-between gap-3"><dt className="text-ink-400">Concurrency</dt><dd className="font-mono">{job.config.concurrency}</dd></div>
          <div className="flex justify-between gap-3"><dt className="text-ink-400">Dataset</dt><dd><Mono title={job.dataset_sha256}>{job.dataset_version}</Mono></dd></div>
          <div className="flex justify-between gap-3"><dt className="text-ink-400">Created</dt><dd className="text-ink-200">{formatDateTime(job.created_at)}</dd></div>
          <div className="flex justify-between gap-3"><dt className="text-ink-400">Finished</dt><dd className="text-ink-200">{formatDateTime(job.finished_at)}</dd></div>
        </dl>
      </Panel>

      <ConfirmDialog
        open={confirming}
        title="Cancel this scan?"
        confirmLabel="Cancel scan"
        busy={cancelling}
        onCancel={() => setConfirming(false)}
        onConfirm={async () => {
          setCancelling(true);
          setCancelError(null);
          try {
            await bff(`/api/jobs/${job.id}/cancel`, Job, { method: "POST", csrf });
            await refresh();
          } catch (e) {
            if (e instanceof ClientApiError) setCancelError(e);
          } finally {
            setCancelling(false);
            setConfirming(false);
          }
        }}
      >
        Checks in progress stop; results saved so far are kept. This cannot be undone.
      </ConfirmDialog>
    </div>
  );
}
