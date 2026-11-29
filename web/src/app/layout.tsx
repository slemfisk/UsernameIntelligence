import "./globals.css";

import type { Metadata, Viewport } from "next";
import { connection } from "next/server";
import type { ReactNode } from "react";

export const metadata: Metadata = {
  title: { default: "Username Intel", template: "%s · Username Intel" },
  description: "Private operator dashboard for the Username Intelligence API.",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export const viewport: Viewport = {
  themeColor: "#07090d",
  width: "device-width",
  initialScale: 1,
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  // every page renders per request: Next.js can only put the CSP nonce (proxy.ts) on scripts
  // it renders now, never on a page prerendered at build time
  await connection();
  return (
    <html lang="en">
      <body className="min-h-screen bg-ink-950 text-ink-100">{children}</body>
    </html>
  );
}
