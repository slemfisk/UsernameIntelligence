// No "use client": server pages pass `hrefFor` (a function, which can't cross into a client
// component); client components (results explorer) pass `onChange`.
import Link from "next/link";

import { buttonClass, cx } from "@/components/shared/ui";

type Props = {
  offset: number;
  limit: number;
  total: number;
  /** client navigation (buttons) ... */
  onChange?: (offset: number) => void;
  /** ... or server navigation (links built from an offset) */
  hrefFor?: (offset: number) => string;
};

export function pageInfo(offset: number, limit: number, total: number) {
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  return {
    page,
    pages,
    from: total === 0 ? 0 : offset + 1,
    to: Math.min(offset + limit, total),
    prev: offset > 0 ? Math.max(0, offset - limit) : null,
    next: offset + limit < total ? offset + limit : null,
  };
}

export function Pagination({ offset, limit, total, onChange, hrefFor }: Props) {
  const info = pageInfo(offset, limit, total);
  const control = (target: number | null, label: string, rel: "prev" | "next") => {
    if (target === null) {
      return (
        <span className={cx(buttonClass.secondary, "pointer-events-none opacity-40")} aria-disabled="true">
          {label}
        </span>
      );
    }
    if (hrefFor) {
      return (
        <Link href={hrefFor(target)} rel={rel} className={buttonClass.secondary}>
          {label}
        </Link>
      );
    }
    return (
      <button type="button" className={buttonClass.secondary} onClick={() => onChange?.(target)}>
        {label}
      </button>
    );
  };
  return (
    <nav aria-label="Pagination" className="mt-3 flex items-center justify-between gap-3 text-sm">
      <span className="text-ink-400">
        {info.from}–{info.to} of {total} · page {info.page}/{info.pages}
      </span>
      <span className="flex gap-2">
        {control(info.prev, "Previous", "prev")}
        {control(info.next, "Next", "next")}
      </span>
    </nav>
  );
}
