"use client";

import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { useCsrf } from "@/components/shared/csrf";
import { buttonClass, cx, ErrorState, inputClass, Notice, Panel } from "@/components/shared/ui";
import { bff } from "@/lib/client-api";
import { ClientApiError } from "@/lib/errors";
import { type CategoryT, Job } from "@/lib/schemas";
import { scanSchema, ScanUsername, splitUsernames } from "@/lib/validation";

type CategoryCount = { category: CategoryT; sites: number };
const NSFW: CategoryT = "xx NSFW xx";

export function NewScanForm({
  categories,
  limits,
}: {
  categories: CategoryCount[];
  limits: { maxUsernames: number; maxConcurrency: number };
}) {
  const router = useRouter();
  const csrf = useCsrf();
  const [usernameText, setUsernameText] = useState("");
  const [mode, setMode] = useState<"all" | "some">("all");
  const [selected, setSelected] = useState<Set<CategoryT>>(new Set());
  const [includeNsfw, setIncludeNsfw] = useState(false);
  const [concurrency, setConcurrency] = useState(Math.min(4, limits.maxConcurrency));
  const [acknowledged, setAcknowledged] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ClientApiError | null>(null);

  const usernames = useMemo(() => splitUsernames(usernameText), [usernameText]);
  const perName = usernames.map((name) => ({ name, check: ScanUsername.safeParse(name) }));
  const regular = categories.filter((c) => c.category !== NSFW);
  const nsfw = categories.find((c) => c.category === NSFW);

  const chosen: CategoryT[] | null =
    mode === "all" ? null : [...selected, ...(includeNsfw && nsfw ? [NSFW] : [])];
  // planned checks, from the API's own per-category site counts (skips may reduce it)
  const sites =
    mode === "all"
      ? regular.reduce((n, c) => n + c.sites, 0) + (includeNsfw ? (nsfw?.sites ?? 0) : 0)
      : categories.filter((c) => chosen?.includes(c.category)).reduce((n, c) => n + c.sites, 0);

  const payload = {
    usernames,
    categories: chosen,
    include_nsfw: mode === "all" && includeNsfw,
    concurrency,
    acknowledged,
  };
  const validation = scanSchema(limits.maxUsernames, limits.maxConcurrency).safeParse(payload);
  const problems = validation.success ? [] : [...new Set(validation.error.issues.map((i) => i.message))];
  const canSubmit = validation.success && !busy && (mode === "all" || (chosen?.length ?? 0) > 0);

  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        if (!canSubmit) return;
        setBusy(true);
        setError(null);
        try {
          const job = await bff("/api/jobs", Job, { method: "POST", body: payload, csrf });
          router.push(`/jobs/${job.id}`);
        } catch (err) {
          setError(err instanceof ClientApiError ? err : new ClientApiError(0, "internal_error", "The scan could not be started."));
          setBusy(false);
        }
      }}
      className="grid gap-5 lg:grid-cols-3"
    >
      <div className="space-y-5 lg:col-span-2">
        <Panel title="Usernames">
          <label htmlFor="usernames" className="mb-1 block text-xs text-ink-300">
            One per line (or comma-separated), up to {limits.maxUsernames}.
          </label>
          <textarea
            id="usernames"
            rows={5}
            value={usernameText}
            onChange={(e) => setUsernameText(e.target.value)}
            spellCheck={false}
            autoCapitalize="off"
            autoComplete="off"
            aria-describedby="usernames-status"
            className={cx(inputClass, "font-mono")}
            placeholder={"alice\nbob"}
          />
          <div id="usernames-status" className="mt-2 flex flex-wrap gap-1.5" aria-live="polite">
            {perName.map(({ name, check }) => (
              <span
                key={name}
                className={cx(
                  "rounded border px-1.5 py-0.5 font-mono text-xs",
                  check.success ? "border-ink-600 text-ink-200" : "border-danger/50 text-danger",
                )}
                title={check.success ? undefined : check.error.issues[0]?.message}
              >
                {name}
                {!check.success && ` — ${check.error.issues[0]?.message}`}
              </span>
            ))}
            <span className={cx("text-xs", usernames.length > limits.maxUsernames ? "text-danger" : "text-ink-400")}>
              {usernames.length}/{limits.maxUsernames}
            </span>
          </div>
        </Panel>

        <Panel title="Categories">
          <fieldset>
            <legend className="sr-only">Which sites to check</legend>
            <div className="flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2">
                <input type="radio" name="mode" checked={mode === "all"} onChange={() => setMode("all")} className="accent-cyan-400" />
                All categories
              </label>
              <label className="flex items-center gap-2">
                <input type="radio" name="mode" checked={mode === "some"} onChange={() => setMode("some")} className="accent-cyan-400" />
                Selected categories
              </label>
            </div>
            {mode === "some" && (
              <div className="mt-3 grid grid-cols-2 gap-1.5 sm:grid-cols-3">
                {regular.map((c) => (
                  <label key={c.category} className="flex items-center justify-between gap-2 rounded border border-ink-700 px-2 py-1 text-sm">
                    <span className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        className="accent-cyan-400"
                        checked={selected.has(c.category)}
                        onChange={(e) => {
                          const next = new Set(selected);
                          if (e.target.checked) next.add(c.category);
                          else next.delete(c.category);
                          setSelected(next);
                        }}
                      />
                      {c.category}
                    </span>
                    <span className="font-mono text-xs text-ink-400">{c.sites}</span>
                  </label>
                ))}
              </div>
            )}
          </fieldset>
          {nsfw && (
            <label className="mt-3 flex items-center gap-2 text-sm text-warn">
              <input type="checkbox" className="accent-amber-500" checked={includeNsfw} onChange={(e) => setIncludeNsfw(e.target.checked)} />
              Include adult (NSFW) sites ({nsfw.sites}) — off by default
            </label>
          )}
        </Panel>

        <Panel title="Concurrency">
          <label htmlFor="concurrency" className="mb-1 block text-xs text-ink-300">
            Checks this scan runs at once (1–{limits.maxConcurrency}). Per-site rate limits still apply.
          </label>
          <select id="concurrency" value={concurrency} onChange={(e) => setConcurrency(Number(e.target.value))} className={cx(inputClass, "w-28")}>
            {Array.from({ length: limits.maxConcurrency }, (_, i) => i + 1).map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </select>
        </Panel>
      </div>

      <div className="space-y-5">
        <Panel title="Summary">
          <dl className="space-y-1.5 text-sm">
            <div className="flex justify-between"><dt className="text-ink-400">Usernames</dt><dd className="font-mono">{usernames.length}</dd></div>
            <div className="flex justify-between"><dt className="text-ink-400">Sites</dt><dd className="font-mono">{sites}</dd></div>
            <div className="flex justify-between"><dt className="text-ink-400">Planned checks</dt><dd className="font-mono text-accent">{usernames.length * sites}</dd></div>
            <div className="flex justify-between"><dt className="text-ink-400">Concurrency</dt><dd className="font-mono">{concurrency}</dd></div>
          </dl>
          <p className="mt-2 text-xs text-ink-400">Sites a username cannot exist on are skipped and reported separately.</p>
        </Panel>

        <Notice>
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-0.5 accent-amber-500" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)} />
            <span>
              I am checking my own usernames, or I have a documented lawful basis. Results are leads to
              verify: a matching username does not show that an account belongs to a particular person.
            </span>
          </label>
        </Notice>

        {problems.length > 0 && usernames.length > 0 && (
          <ul className="list-inside list-disc text-sm text-ink-300" aria-live="polite">
            {problems.map((p) => <li key={p}>{p}</li>)}
          </ul>
        )}
        {error && <ErrorState code={error.code} message={error.message} />}

        <button type="submit" className={cx(buttonClass.primary, "w-full")} disabled={!canSubmit}>
          {busy ? "Starting…" : "Start scan"}
        </button>
      </div>
    </form>
  );
}
