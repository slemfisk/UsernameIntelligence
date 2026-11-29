import Link from "next/link";
import type { ReactNode } from "react";

import { messageFor } from "@/lib/errors";
import { STATE_LABEL, VERDICT_LABEL } from "@/lib/format";
import type { JobStateT, VerdictT } from "@/lib/schemas";

/** Small, server-safe building blocks (no client state). */

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

export function Panel({
  title,
  actions,
  children,
  className,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cx("rounded-lg border border-ink-700 bg-ink-900", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-ink-700 px-4 py-2.5">
          {title && <h2 className="text-sm font-medium text-ink-200">{title}</h2>}
          {actions}
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-lg font-semibold tracking-tight text-ink-100">{title}</h1>
        {description && <p className="mt-0.5 text-sm text-ink-300">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

export function Stat({
  label,
  value,
  hint,
  tone = "default",
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "default" | "accent" | "warn" | "danger";
}) {
  const color = {
    default: "text-ink-100",
    accent: "text-accent",
    warn: "text-warn",
    danger: "text-danger",
  }[tone];
  return (
    <div className="rounded-lg border border-ink-700 bg-ink-900 px-3.5 py-3">
      <dt className="text-xs uppercase tracking-wide text-ink-400">{label}</dt>
      <dd className={cx("mt-1 font-mono text-xl", color)}>{value}</dd>
      {hint && <dd className="mt-0.5 text-xs text-ink-400">{hint}</dd>}
    </div>
  );
}

const VERDICT_STYLE: Record<VerdictT, { cls: string; icon: string }> = {
  found: { cls: "border-accent/40 bg-accent/10 text-accent", icon: "●" },
  not_found: { cls: "border-ink-600 bg-ink-800 text-ink-300", icon: "○" },
  unknown: { cls: "border-warn/40 bg-warn/10 text-warn", icon: "?" },
  blocked: { cls: "border-warn/60 bg-warn-dim/40 text-warn", icon: "⊘" },
  error: { cls: "border-danger/50 bg-danger/10 text-danger", icon: "!" },
};

/** Text + symbol + color, so the five verdicts are distinguishable without color too. */
export function VerdictBadge({ verdict }: { verdict: VerdictT }) {
  const s = VERDICT_STYLE[verdict];
  return (
    <span
      className={cx(
        "inline-flex items-center gap-1 whitespace-nowrap rounded border px-1.5 py-0.5 text-xs font-medium",
        s.cls,
      )}
      data-verdict={verdict}
    >
      <span aria-hidden="true">{s.icon}</span>
      {VERDICT_LABEL[verdict]}
    </span>
  );
}

const STATE_STYLE: Record<JobStateT, string> = {
  pending: "border-ink-600 text-ink-200",
  running: "border-accent/50 text-accent",
  completed: "border-ink-600 text-ink-100",
  cancelled: "border-ink-600 text-ink-300",
  failed: "border-danger/50 text-danger",
  interrupted: "border-warn/60 text-warn",
};

export function StateBadge({ state }: { state: JobStateT }) {
  return (
    <span
      className={cx(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded border bg-ink-850 px-1.5 py-0.5 text-xs font-medium",
        STATE_STYLE[state],
      )}
      data-state={state}
    >
      {state === "running" && (
        <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-accent motion-safe:animate-pulse" />
      )}
      {STATE_LABEL[state]}
    </span>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden="true" className={cx("animate-pulse rounded bg-ink-800", className)} />;
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-ink-700 px-4 py-8 text-center">
      <p className="text-sm font-medium text-ink-200">{title}</p>
      {children && <div className="mt-1 text-sm text-ink-400">{children}</div>}
    </div>
  );
}

export function ErrorState({
  code,
  message,
  action,
}: {
  code: string;
  message?: string;
  action?: ReactNode;
}) {
  const signIn = code === "unauthorized" || code === "session_expired";
  return (
    <div role="alert" className="rounded-lg border border-danger/40 bg-danger/5 px-4 py-3 text-sm">
      <p className="font-medium text-danger">{message ?? messageFor(code)}</p>
      <p className="mt-0.5 font-mono text-xs text-ink-400">code: {code}</p>
      {(action || signIn) && (
        <div className="mt-2">
          {action ??
            (signIn && (
              <Link href="/login" className="text-accent underline underline-offset-2">
                Sign in
              </Link>
            ))}
        </div>
      )}
    </div>
  );
}

export function Notice({ tone = "warn", children }: { tone?: "warn" | "info"; children: ReactNode }) {
  return (
    <div
      className={cx(
        "rounded-lg border px-3.5 py-2.5 text-sm",
        tone === "warn" ? "border-warn/40 bg-warn/5 text-warn" : "border-ink-700 bg-ink-850 text-ink-200",
      )}
    >
      {children}
    </div>
  );
}

export function Mono({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span className="font-mono text-xs text-ink-200" title={title}>
      {children}
    </span>
  );
}

export function ButtonLink({
  href,
  children,
  variant = "secondary",
  download,
}: {
  href: string;
  children: ReactNode;
  variant?: "primary" | "secondary";
  download?: boolean;
}) {
  const cls = cx(
    "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm font-medium",
    variant === "primary"
      ? "border-accent bg-accent text-ink-950 hover:bg-accent/90"
      : "border-ink-600 bg-ink-850 text-ink-100 hover:border-ink-400",
  );
  if (download) {
    return (
      // a file download from a route handler, not a page navigation
      <a href={href} className={cls} download>
        {children}
      </a>
    );
  }
  return (
    <Link href={href} className={cls}>
      {children}
    </Link>
  );
}

export const buttonClass = {
  primary:
    "inline-flex items-center justify-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-sm font-medium text-ink-950 hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50",
  secondary:
    "inline-flex items-center justify-center gap-1.5 rounded-md border border-ink-600 bg-ink-850 px-3 py-1.5 text-sm font-medium text-ink-100 hover:border-ink-400 disabled:cursor-not-allowed disabled:opacity-50",
  danger:
    "inline-flex items-center justify-center gap-1.5 rounded-md border border-danger/60 bg-danger/10 px-3 py-1.5 text-sm font-medium text-danger hover:bg-danger/20 disabled:cursor-not-allowed disabled:opacity-50",
};

export const inputClass =
  "w-full rounded-md border border-ink-600 bg-ink-850 px-2.5 py-1.5 text-sm text-ink-100 placeholder:text-ink-400 focus:border-accent focus:outline-none";
