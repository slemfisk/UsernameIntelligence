import { redirect } from "next/navigation";
import type { ReactNode } from "react";

import { AppShell } from "@/components/layout/app-shell";
import { CsrfProvider } from "@/components/shared/csrf";
import { csrfTokenForSession, currentSession } from "@/lib/server/auth";

export const dynamic = "force-dynamic";

/** Every dashboard page re-checks the session on the server (proxy.ts is only a first filter). */
export default async function DashboardLayout({ children }: { children: ReactNode }) {
  const session = await currentSession();
  if (!session) redirect("/login");
  const csrf = await csrfTokenForSession(session);
  return (
    <CsrfProvider token={csrf}>
      <AppShell>{children}</AppShell>
    </CsrfProvider>
  );
}
