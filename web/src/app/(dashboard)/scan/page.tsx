import type { Metadata } from "next";

import { NewScanForm } from "@/components/scan/new-scan-form";
import { ErrorState, PageHeader } from "@/components/shared/ui";
import { api } from "@/lib/server/api";
import { uiLimits } from "@/lib/server/config";
import { load } from "@/lib/server/load";

export const metadata: Metadata = { title: "New scan" };
export const dynamic = "force-dynamic";

export default async function NewScanPage() {
  const categories = await load(() => api.categories());
  const limits = uiLimits();
  return (
    <>
      <PageHeader
        title="New scan"
        description="Check usernames against the sites in the curated dataset. Only usernames are accepted: never URLs or other destinations."
      />
      {categories.ok ? (
        <NewScanForm categories={categories.data.items} limits={limits} />
      ) : (
        <ErrorState code={categories.code} message={categories.message} />
      )}
    </>
  );
}
