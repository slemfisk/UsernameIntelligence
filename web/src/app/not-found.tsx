import Link from "next/link";

export default function NotFound() {
  return (
    <main className="flex min-h-[60vh] flex-col items-center justify-center gap-2 px-4 text-center">
      <h1 className="text-base font-semibold">Not found</h1>
      <p className="text-sm text-ink-300">
        This page or job does not exist, or it is no longer stored.
      </p>
      <Link href="/" className="text-sm text-accent underline underline-offset-2">
        Back to overview
      </Link>
    </main>
  );
}
