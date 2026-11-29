"use client";

import { ErrorState, buttonClass } from "@/components/shared/ui";

export default function DashboardError({ reset }: { error: Error; reset: () => void }) {
  return (
    <ErrorState
      code="internal_error"
      action={
        <button type="button" className={buttonClass.secondary} onClick={reset}>
          Try again
        </button>
      }
    />
  );
}
