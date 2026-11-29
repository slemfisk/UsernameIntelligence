"use client";

import { createContext, type ReactNode, useContext } from "react";

const CsrfContext = createContext<string>("");

/** The per-session CSRF token, rendered by the (server) dashboard layout. */
export function CsrfProvider({ token, children }: { token: string; children: ReactNode }) {
  return <CsrfContext.Provider value={token}>{children}</CsrfContext.Provider>;
}

export function useCsrf(): string {
  return useContext(CsrfContext);
}
