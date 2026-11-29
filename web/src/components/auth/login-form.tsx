"use client";

import { useRouter } from "next/navigation";

import { safeNextPath } from "@/lib/validation";
import { useState } from "react";

import { buttonClass, inputClass } from "@/components/shared/ui";
import { messageFor } from "@/lib/errors";

export function LoginForm({ next }: { next: string }) {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError(null);
        try {
          const res = await fetch("/api/auth/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ password }),
            credentials: "same-origin",
          });
          if (res.ok) {
            router.replace(safeNextPath(next)); // re-checked: the prop is not trusted either
            router.refresh();
            return;
          }
          const body: unknown = await res.json().catch(() => null);
          const code =
            typeof body === "object" && body && "error" in body
              ? String((body as { error: { code?: unknown } }).error.code ?? "login_failed")
              : "login_failed";
          setError(messageFor(code));
        } catch {
          setError("The dashboard server is unreachable.");
        } finally {
          setBusy(false);
          setPassword("");
        }
      }}
      className="space-y-3"
    >
      <div>
        <label htmlFor="password" className="mb-1 block text-xs font-medium text-ink-300">
          Password
        </label>
        <input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className={inputClass}
        />
      </div>
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
      <button type="submit" className={`${buttonClass.primary} w-full`} disabled={busy || !password}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
