"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Pagination } from "@/components/shared/pagination";
import {
  buttonClass,
  cx,
  EmptyState,
  ErrorState,
  inputClass,
  Mono,
  Notice,
  Skeleton,
  VerdictBadge,
} from "@/components/shared/ui";
import { type ResultFilters, useResults } from "@/hooks/use-results";
import { VERDICT_LABEL } from "@/lib/format";
import { CATEGORIES, type CategoryT, type JobT, type ResultRowT, VERDICTS, type VerdictT } from "@/lib/schemas";

export const PAGE_SIZE = 50;

function readFilters(params: URLSearchParams): ResultFilters {
  const verdict = params.get("verdict");
  const category = params.get("category");
  const offset = Number(params.get("offset") ?? "0");
  return {
    verdict: (VERDICTS as readonly string[]).includes(verdict ?? "") ? (verdict as VerdictT) : undefined,
    category: (CATEGORIES as readonly string[]).includes(category ?? "") ? (category as CategoryT) : undefined,
    username: params.get("username") || undefined,
    site_id: params.get("site_id") || undefined,
    offset: Number.isSafeInteger(offset) && offset >= 0 ? offset : 0,
    limit: PAGE_SIZE,
  };
}

function Confidence({ row }: { row: ResultRowT }) {
  return (
    <span
      className="inline-flex items-center gap-1.5"
      title={`Heuristic evidence strength ${row.confidence}: how strongly this site's response supports the verdict. Not a probability.`}
    >
      <span className="h-1 w-10 overflow-hidden rounded bg-ink-800" aria-hidden="true">
        <span className="block h-full bg-accent" style={{ width: `${Math.round(row.confidence * 100)}%` }} />
      </span>
      <span className="font-mono text-xs text-ink-200">{row.confidence.toFixed(2)}</span>
      <span className="text-xs text-ink-400">{row.confidence_level} (heuristic)</span>
    </span>
  );
}

function Evidence({ row }: { row: ResultRowT }) {
  return (
    <details className="group text-xs">
      <summary className="cursor-pointer select-none text-ink-300 hover:text-ink-100">
        {row.evidence.length} signal{row.evidence.length === 1 ? "" : "s"}
      </summary>
      <div className="mt-1 space-y-1 rounded border border-ink-700 bg-ink-950 p-2">
        <p className="text-ink-300">{row.reason}</p>
        {row.explanation && (
          <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-ink-300">
            <dt className="text-ink-400">Rule</dt>
            <dd className="font-mono">{row.explanation.rule}</dd>
            {row.explanation.conflicting.length > 0 && (
              <>
                <dt className="text-ink-400">Conflicting</dt>
                <dd className="font-mono text-warn">{row.explanation.conflicting.join(", ")}</dd>
              </>
            )}
            {row.explanation.uncertainty && (
              <>
                <dt className="text-ink-400">Uncertain because</dt>
                <dd>{row.explanation.uncertainty}</dd>
              </>
            )}
            {row.explanation.affected_by_blocking && (
              <>
                <dt className="text-ink-400">Access control</dt>
                <dd className="text-warn">detected; the response may not reflect the account</dd>
              </>
            )}
          </dl>
        )}
        {row.evidence.map((e, i) => (
          <p key={i} className="font-mono">
            <span className={e.effect === "supports" ? "text-accent" : e.effect === "contradicts" ? "text-warn" : "text-ink-400"}>
              {e.effect}
            </span>{" "}
            <span className="text-ink-200">{e.signal}</span>{" "}
            <span className="text-ink-400">({e.weight})</span> — <span className="text-ink-300">{e.detail}</span>
          </p>
        ))}
        {row.error_kind && <p className="text-danger">transport error: {row.error_kind}</p>}
      </div>
    </details>
  );
}

function ProfileLink({ row }: { row: ResultRowT }) {
  if (!row.url) return <span className="text-xs text-ink-400">—</span>;
  return (
    <a
      href={row.url}
      target="_blank"
      rel="noopener noreferrer nofollow"
      referrerPolicy="no-referrer"
      className="text-xs text-accent hover:underline"
      title="Opens the site directly: the site sees your IP address"
    >
      open ↗
    </a>
  );
}

export function ResultsExplorer({ job, categories }: { job: JobT; categories: CategoryT[] }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const filters = readFilters(new URLSearchParams(params.toString()));
  const { page, error, loading } = useResults(job.id, filters);
  const [siteDraft, setSiteDraft] = useState(filters.site_id ?? "");

  function update(patch: Partial<ResultFilters>) {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries({ ...patch, offset: patch.offset ?? 0 })) {
      if (value === undefined || value === "" || (key === "offset" && value === 0)) next.delete(key);
      else next.set(key, String(value));
    }
    router.replace(`${pathname}${next.size ? `?${next.toString()}` : ""}`, { scroll: false });
  }

  const select = cx(inputClass, "w-auto");
  return (
    <div className="space-y-4">
      <Notice tone="info">
        Found means the site showed a public profile signal for that username: a lead to verify, not
        proof that it belongs to a particular person. Not found means this site showed no account for
        this exact username, not that the person has no account anywhere. Unknown, blocked and error
        mean the site gave no reliable answer; they are never evidence of absence. Confidence is a
        heuristic evidence strength, not a probability.
      </Notice>

      <form
        className="flex flex-wrap items-end gap-3"
        aria-label="Filter results"
        onSubmit={(e) => {
          e.preventDefault();
          update({ site_id: siteDraft.trim() || undefined });
        }}
      >
        <label className="text-xs text-ink-300">
          Verdict
          <select className={cx(select, "mt-1 block")} value={filters.verdict ?? ""} onChange={(e) => update({ verdict: (e.target.value || undefined) as VerdictT | undefined })}>
            <option value="">All</option>
            {VERDICTS.map((v) => <option key={v} value={v}>{VERDICT_LABEL[v]}</option>)}
          </select>
        </label>
        <label className="text-xs text-ink-300">
          Username
          <select className={cx(select, "mt-1 block")} value={filters.username ?? ""} onChange={(e) => update({ username: e.target.value || undefined })}>
            <option value="">All</option>
            {job.config.usernames.map((u) => <option key={u} value={u}>{u}</option>)}
          </select>
        </label>
        <label className="text-xs text-ink-300">
          Category
          <select className={cx(select, "mt-1 block")} value={filters.category ?? ""} onChange={(e) => update({ category: (e.target.value || undefined) as CategoryT | undefined })}>
            <option value="">All</option>
            {categories.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <label className="text-xs text-ink-300">
          Site ID
          <input className={cx(inputClass, "mt-1 block w-44 font-mono")} value={siteDraft} placeholder="e.g. github" onChange={(e) => setSiteDraft(e.target.value)} />
        </label>
        <button type="submit" className={buttonClass.secondary}>Apply</button>
        {(filters.verdict || filters.username || filters.category || filters.site_id) && (
          <button type="button" className={buttonClass.secondary} onClick={() => { setSiteDraft(""); update({ verdict: undefined, username: undefined, category: undefined, site_id: undefined }); }}>
            Clear filters
          </button>
        )}
      </form>

      {error ? (
        <ErrorState code={error.code} message={error.message} />
      ) : !page ? (
        <div className="space-y-2" aria-busy="true"><Skeleton className="h-8" /><Skeleton className="h-8" /><Skeleton className="h-8" /></div>
      ) : page.items.length === 0 ? (
        <EmptyState title="No results match these filters">
          {job.progress.completed === 0 ? "The scan has not produced results yet." : "Try clearing a filter."}
        </EmptyState>
      ) : (
        <div className={cx(loading && "opacity-60")} aria-busy={loading}>
          <div className="hidden overflow-x-auto md:block" data-layout="table">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-ink-700 text-xs uppercase tracking-wide text-ink-400">
                <tr>
                  <th scope="col" className="py-2 pr-3 font-medium">Verdict</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Site</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Username</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Confidence</th>
                  <th scope="col" className="py-2 pr-3 font-medium">HTTP</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Evidence</th>
                  <th scope="col" className="py-2 font-medium">Profile</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-ink-800 align-top">
                {page.items.map((r) => (
                  <tr key={`${r.username}/${r.site_id}`}>
                    <td className="py-2 pr-3"><VerdictBadge verdict={r.verdict} /></td>
                    <td className="py-2 pr-3">
                      <button type="button" className="text-left text-ink-100 hover:text-accent" title="Filter by this site" onClick={() => { setSiteDraft(r.site_id); update({ site_id: r.site_id }); }}>
                        {r.site}
                      </button>
                      <div className="text-xs text-ink-400"><Mono>{r.site_id}</Mono> · {r.category}</div>
                    </td>
                    <td className="py-2 pr-3"><Mono>{r.username}</Mono></td>
                    <td className="py-2 pr-3"><Confidence row={r} /></td>
                    <td className="py-2 pr-3 font-mono text-xs text-ink-300">{r.http_status ?? "—"}</td>
                    <td className="max-w-sm py-2 pr-3"><Evidence row={r} /></td>
                    <td className="py-2"><ProfileLink row={r} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <ul className="space-y-2 md:hidden" data-layout="cards">
            {page.items.map((r) => (
              <li key={`${r.username}/${r.site_id}`} className="rounded-lg border border-ink-700 bg-ink-850 p-3 text-sm">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-ink-100">{r.site}</span>
                  <VerdictBadge verdict={r.verdict} />
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                  <Mono>{r.username}</Mono>
                  <span className="text-xs text-ink-400">{r.category}</span>
                  <span className="font-mono text-xs text-ink-400">HTTP {r.http_status ?? "—"}</span>
                  <ProfileLink row={r} />
                </div>
                <div className="mt-1.5"><Confidence row={r} /></div>
                <div className="mt-1.5"><Evidence row={r} /></div>
              </li>
            ))}
          </ul>
          <Pagination
            offset={page.offset}
            limit={page.limit}
            total={page.total}
            onChange={(offset) => update({ offset })}
          />
        </div>
      )}
    </div>
  );
}
