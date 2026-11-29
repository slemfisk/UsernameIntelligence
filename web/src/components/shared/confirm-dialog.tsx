"use client";

import { type ReactNode, useEffect, useRef } from "react";

import { buttonClass } from "@/components/shared/ui";

/** Native <dialog>: focus trap, Escape to close and inert background come from the browser. */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel,
  busy = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
    } else if (!open && dialog.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-labelledby="confirm-title"
      onCancel={(e) => {
        e.preventDefault();
        onCancel();
      }}
      className="m-auto w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-ink-600 bg-ink-900 p-0 text-ink-100"
    >
      <div className="p-4">
        <h2 id="confirm-title" className="text-base font-semibold">
          {title}
        </h2>
        <div className="mt-2 text-sm text-ink-300">{children}</div>
      </div>
      <div className="flex justify-end gap-2 border-t border-ink-700 px-4 py-3">
        <button type="button" className={buttonClass.secondary} onClick={onCancel} autoFocus>
          Keep running
        </button>
        <button type="button" className={buttonClass.danger} onClick={onConfirm} disabled={busy}>
          {busy ? "Cancelling…" : confirmLabel}
        </button>
      </div>
    </dialog>
  );
}
