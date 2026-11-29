"use client";

import { useEffect, useState } from "react";

import { bff } from "@/lib/client-api";
import { ClientApiError } from "@/lib/errors";
import { type CategoryT, ResultsPage, type ResultsPageT, type VerdictT } from "@/lib/schemas";

export type ResultFilters = {
  verdict?: VerdictT | undefined;
  username?: string | undefined;
  site_id?: string | undefined;
  category?: CategoryT | undefined;
  offset: number;
  limit: number;
};

export function resultsUrl(jobId: string, f: ResultFilters): `/api/${string}` {
  const q = new URLSearchParams({ offset: String(f.offset), limit: String(f.limit) });
  for (const key of ["verdict", "username", "site_id", "category"] as const) {
    const value = f[key];
    if (value) q.set(key, value);
  }
  return `/api/jobs/${jobId}/results?${q.toString()}`;
}

/** One results page; stale responses are discarded when the filters change. */
export function useResults(jobId: string, filters: ResultFilters, refreshKey = 0) {
  const url = resultsUrl(jobId, filters);
  const [state, setState] = useState<{
    url: string | null;
    page: ResultsPageT | null;
    error: ClientApiError | null;
  }>({ url: null, page: null, error: null });

  useEffect(() => {
    const controller = new AbortController();
    bff(url, ResultsPage, { signal: controller.signal })
      .then((page) => setState({ url, page, error: null }))
      .catch((e: unknown) => {
        if (e instanceof ClientApiError) setState((s) => ({ url, page: s.page, error: e }));
      });
    return () => controller.abort();
  }, [url, refreshKey]);

  return { page: state.page, error: state.error, loading: state.url !== url };
}
