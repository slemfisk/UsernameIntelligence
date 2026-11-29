"use client";

import { useEffect, useReducer, useRef } from "react";

import {
  EVENT_TYPES,
  EventPayload,
  type EventPayloadT,
  JobEvent,
  type JobT,
  TERMINAL_EVENTS,
  isTerminalState,
} from "@/lib/schemas";

/**
 * Live job state from the SSE relay (/api/jobs/{id}/events).
 *
 * - Native EventSource: same-origin, so the session cookie is sent; it reconnects on its own
 *   and resends the last event ID (Last-Event-ID), which the relay forwards to the API.
 * - Dedupe: events with an ID at or below the last one applied are ignored (replays after a
 *   reconnect). Resync snapshots (no SSE id line, data.resync) replace the counters but don't
 *   move the cursor. Heartbeats only refresh "last seen".
 * - The stream is closed after a terminal event (otherwise EventSource would reconnect to a
 *   finished job forever). Closing never cancels the scan.
 */

export type Connection = "idle" | "connecting" | "live" | "reconnecting" | "ended" | "failed";

export type LiveState = {
  snapshot: EventPayloadT;
  lastEventId: number;
  connection: Connection;
  lastSeenAt: number | null;
  terminal: (typeof TERMINAL_EVENTS)[number] | null;
  resyncs: number;
};

type Action =
  | { type: "connection"; connection: Connection }
  | { type: "event"; raw: string; now: number };

export function snapshotFromJob(job: JobT): EventPayloadT {
  return {
    state: job.state,
    total: job.progress.total,
    completed: job.progress.completed,
    skipped: job.progress.skipped,
    counts: job.progress.counts,
    cancel_requested: job.cancel_requested,
  };
}

export function initialLiveState(job: JobT): LiveState {
  return {
    snapshot: snapshotFromJob(job),
    lastEventId: 0,
    connection: isTerminalState(job.state) ? "ended" : "idle",
    lastSeenAt: null,
    terminal: null,
    resyncs: 0,
  };
}

const TERMINAL = new Set<string>(TERMINAL_EVENTS);

export function liveReducer(state: LiveState, action: Action): LiveState {
  if (action.type === "connection") {
    if (state.connection === "ended") return state; // a finished stream stays finished
    return { ...state, connection: action.connection };
  }
  let parsed;
  try {
    parsed = JobEvent.safeParse(JSON.parse(action.raw));
  } catch {
    return state;
  }
  if (!parsed.success) return state;
  const event = parsed.data;
  const seen = { ...state, lastSeenAt: action.now };
  if (event.type === "heartbeat") return seen;
  const payload = EventPayload.safeParse(event.data);
  if (!payload.success) return seen;
  const data = payload.data;
  if (data.resync) {
    // snapshot instead of missed events: counters jump, the cursor stays where it is
    return { ...seen, snapshot: data, resyncs: state.resyncs + 1 };
  }
  if (event.id <= state.lastEventId) return seen; // replayed after a reconnect
  const terminal = TERMINAL.has(event.type) ? (event.type as LiveState["terminal"]) : null;
  return {
    ...seen,
    snapshot: data,
    lastEventId: event.id,
    terminal: terminal ?? state.terminal,
    connection: terminal ? "ended" : state.connection,
  };
}

export type EventSourceFactory = (url: string) => EventSource;

const defaultFactory: EventSourceFactory = (url) => new EventSource(url);

export function useJobEvents(
  job: JobT,
  { enabled = true, factory }: { enabled?: boolean; factory?: EventSourceFactory } = {},
): LiveState {
  // No `factory = defaultFactory` default: minifiers may inline the constant there as a fresh
  // arrow per call, which changes the effect deps every render and reopens the stream forever.
  const [state, dispatch] = useReducer(liveReducer, job, initialLiveState);
  const ended = state.connection === "ended";
  const sourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    if (!enabled || ended) return;
    const source = (factory ?? defaultFactory)(`/api/jobs/${job.id}/events`);
    sourceRef.current = source;
    dispatch({ type: "connection", connection: "connecting" });
    source.onopen = () => dispatch({ type: "connection", connection: "live" });
    source.onerror = () => {
      // CONNECTING: the browser retries by itself (with Last-Event-ID); CLOSED: it gave up
      // (e.g. 401/404 from the relay), so the page falls back to plain status requests.
      dispatch({
        type: "connection",
        connection: source.readyState === EventSource.CLOSED ? "failed" : "reconnecting",
      });
    };
    const onEvent = (e: MessageEvent<string>) => {
      dispatch({ type: "event", raw: e.data, now: Date.now() });
    };
    for (const type of EVENT_TYPES) source.addEventListener(type, onEvent as EventListener);
    return () => {
      for (const type of EVENT_TYPES) source.removeEventListener(type, onEvent as EventListener);
      source.close(); // leaving the page never cancels the scan
      sourceRef.current = null;
    };
  }, [enabled, ended, factory, job.id]);

  useEffect(() => {
    if (ended) sourceRef.current?.close();
  }, [ended]);

  return state;
}
