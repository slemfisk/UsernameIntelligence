"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useState } from "react";

import { useCsrf } from "@/components/shared/csrf";
import { cx } from "@/components/shared/ui";

const NAV = [
  { href: "/", label: "Overview" },
  { href: "/scan", label: "New scan" },
  { href: "/history", label: "History" },
  { href: "/dataset", label: "Dataset" },
  { href: "/settings", label: "Settings" },
] as const;

function isActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

function NavLinks({ pathname, onNavigate }: { pathname: string; onNavigate?: () => void }) {
  return (
    <ul className="flex flex-col gap-0.5">
      {NAV.map((item) => {
        const active = isActive(pathname, item.href) || (item.href === "/history" && pathname.startsWith("/jobs/"));
        return (
          <li key={item.href}>
            <Link
              href={item.href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              className={cx(
                "block rounded-md px-2.5 py-1.5 text-sm",
                active ? "bg-ink-800 text-accent" : "text-ink-300 hover:bg-ink-850 hover:text-ink-100",
              )}
            >
              {item.label}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

function SignOut() {
  const csrf = useCsrf();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  return (
    <button
      type="button"
      disabled={busy}
      onClick={async () => {
        setBusy(true);
        await fetch("/api/auth/logout", {
          method: "POST",
          headers: { "X-CSRF-Token": csrf },
          credentials: "same-origin",
        }).catch(() => undefined);
        router.replace("/login");
        router.refresh();
      }}
      className="w-full rounded-md px-2.5 py-1.5 text-left text-sm text-ink-400 hover:bg-ink-850 hover:text-ink-100"
    >
      {busy ? "Signing out…" : "Sign out"}
    </button>
  );
}

function Brand() {
  return (
    <Link href="/" className="flex items-center gap-2 text-sm font-semibold text-ink-100">
      <span aria-hidden="true" className="inline-block h-2.5 w-2.5 rounded-sm bg-accent" />
      Username Intel
    </Link>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <div className="min-h-screen md:flex">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-ink-800 focus:px-3 focus:py-1.5"
      >
        Skip to content
      </a>

      {/* desktop / tablet: fixed sidebar */}
      <aside className="hidden w-52 shrink-0 border-r border-ink-700 bg-ink-900 md:flex md:flex-col">
        <div className="px-4 py-4">
          <Brand />
          <p className="mt-0.5 text-xs text-ink-400">Operator dashboard</p>
        </div>
        <nav aria-label="Main" className="flex-1 px-2">
          <NavLinks pathname={pathname} />
        </nav>
        <div className="border-t border-ink-700 p-2">
          <SignOut />
        </div>
      </aside>

      {/* mobile: top bar with a disclosure menu */}
      <header className="sticky top-0 z-20 border-b border-ink-700 bg-ink-900/95 backdrop-blur md:hidden">
        <div className="flex items-center justify-between px-4 py-2.5">
          <Brand />
          <button
            type="button"
            aria-expanded={menuOpen}
            aria-controls="mobile-nav"
            onClick={() => setMenuOpen((o) => !o)}
            className="rounded-md border border-ink-600 px-2.5 py-1 text-sm text-ink-200"
          >
            {menuOpen ? "Close" : "Menu"}
          </button>
        </div>
        {menuOpen && (
          <nav id="mobile-nav" aria-label="Main" className="border-t border-ink-700 px-2 py-2">
            <NavLinks pathname={pathname} onNavigate={() => setMenuOpen(false)} />
            <div className="mt-1 border-t border-ink-700 pt-1">
              <SignOut />
            </div>
          </nav>
        )}
      </header>

      <main id="main" className="min-w-0 flex-1 px-4 py-5 sm:px-6 lg:px-8">
        <div className="mx-auto max-w-7xl">{children}</div>
      </main>
    </div>
  );
}
