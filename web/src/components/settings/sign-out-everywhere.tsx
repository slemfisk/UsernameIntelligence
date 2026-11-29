"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ConfirmDialog } from "@/components/shared/confirm-dialog";
import { useCsrf } from "@/components/shared/csrf";
import { buttonClass, ErrorState } from "@/components/shared/ui";

/** Ends every dashboard session (this one too) through the CSRF-protected BFF route. */
export function SignOutEverywhere() {
  const csrf = useCsrf();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  return (
    <>
      <button type="button" className={buttonClass.danger} onClick={() => setOpen(true)}>
        Sign out everywhere
      </button>
      {failed && (
        <div className="mt-3">
          <ErrorState code="internal_error" message="Could not end the sessions. Try again." />
        </div>
      )}
      <ConfirmDialog
        open={open}
        title="Sign out everywhere?"
        confirmLabel="Sign out everywhere"
        busy={busy}
        onCancel={() => setOpen(false)}
        onConfirm={async () => {
          setBusy(true);
          setFailed(false);
          const response = await fetch("/api/auth/logout-all", {
            method: "POST",
            headers: { "X-CSRF-Token": csrf },
            credentials: "same-origin",
          }).catch(() => null);
          if (response?.ok) {
            router.replace("/login");
            router.refresh();
            return;
          }
          setBusy(false);
          setOpen(false);
          setFailed(true);
        }}
      >
        Every browser signed in to this dashboard, including this one, is signed out immediately.
        Running scans are not affected.
      </ConfirmDialog>
    </>
  );
}
