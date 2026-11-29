"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { bff } from "@/lib/client-api";
import { ClientApiError } from "@/lib/errors";
import { Job, type JobT } from "@/lib/schemas";

/** The job's REST view (timestamps, final state). Refreshed on demand and as an SSE fallback. */
export function useJob(initial: JobT, { pollMs }: { pollMs?: number } = {}) {
  const [job, setJob] = useState(initial);
  const [error, setError] = useState<ClientApiError | null>(null);
  const inFlight = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    try {
      setJob(await bff(`/api/jobs/${initial.id}`, Job, { signal: controller.signal }));
      setError(null);
    } catch (e) {
      if (e instanceof ClientApiError) setError(e);
    }
  }, [initial.id]);

  useEffect(() => {
    if (!pollMs) return;
    const timer = setInterval(() => void refresh(), pollMs);
    return () => clearInterval(timer);
  }, [pollMs, refresh]);

  useEffect(() => () => inFlight.current?.abort(), []);

  return { job, error, refresh };
}
