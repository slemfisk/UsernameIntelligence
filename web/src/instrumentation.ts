/** Runs once when the Next.js server starts (Node.js runtime only). */
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { installShutdownHandler } = await import("@/lib/server/shutdown");
    installShutdownHandler();
  }
}
