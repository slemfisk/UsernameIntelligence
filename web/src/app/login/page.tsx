import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { LoginForm } from "@/components/auth/login-form";
import { currentSession } from "@/lib/server/auth";
import { safeNextPath } from "@/lib/validation";

export const metadata: Metadata = { title: "Sign in" };
export const dynamic = "force-dynamic";

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const next = safeNextPath((await searchParams).next);
  if (await currentSession()) redirect(next);
  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm rounded-lg border border-ink-700 bg-ink-900 p-6">
        <div className="mb-5 flex items-center gap-2">
          <span aria-hidden="true" className="inline-block h-2.5 w-2.5 rounded-sm bg-accent" />
          <h1 className="text-base font-semibold">Username Intel</h1>
        </div>
        <p className="mb-4 text-sm text-ink-300">
          Private operator dashboard. Sign in with the operator password.
        </p>
        <LoginForm next={next} />
      </div>
    </main>
  );
}
