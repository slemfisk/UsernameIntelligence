/**
 * The dashboard's Content Security Policy (pages). Scripts run only with this response's nonce:
 * Next.js reads the nonce from the request's Content-Security-Policy header (set in proxy.ts)
 * and puts it on every script it renders; 'strict-dynamic' lets those scripts load the app's
 * chunks. No 'unsafe-inline' for scripts. Styles keep 'unsafe-inline' because React style
 * attributes (e.g. progress bar widths) can't carry nonces; CSS can't run script.
 */
export function pageCsp(nonce: string, dev: boolean): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "base-uri 'none'",
    "object-src 'none'",
  ].join("; ");
}

/** API responses are data, never documents. */
export const API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'";

export function newNonce(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return btoa(String.fromCharCode(...bytes));
}
