import type { Metadata } from "next";

import { SignOutEverywhere } from "@/components/settings/sign-out-everywhere";
import { ErrorState, Mono, Notice, PageHeader, Panel } from "@/components/shared/ui";
import { api } from "@/lib/server/api";
import { serverConfig, uiLimits } from "@/lib/server/config";
import { load } from "@/lib/server/load";

import packageJson from "../../../../package.json";

export const metadata: Metadata = { title: "Settings" };
export const dynamic = "force-dynamic";

const MIB = 1024 * 1024;
const mib = (bytes: number) => `${(bytes / MIB).toFixed(1)} MiB`;

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-4 gap-y-0.5 py-1.5">
      <dt className="text-ink-400">{label}</dt>
      <dd className="text-right text-ink-100">{children}</dd>
    </div>
  );
}

export default async function SettingsPage() {
  const [health, sites, categories, status] = await Promise.all([
    load(() => api.health()),
    load(() => api.sites({ offset: 0, limit: 1 })),
    load(() => api.categories()),
    load(() => api.status()),
  ]);
  const limits = uiLimits();
  const config = serverConfig();

  return (
    <>
      <PageHeader title="Settings" description="Read-only. Credentials and server configuration are never shown here." />
      <div className="grid gap-5 lg:grid-cols-2">
        <Panel title="API connectivity">
          <dl className="divide-y divide-ink-800 text-sm">
            <Row label="Status">
              {health.ok ? (health.data.status === "ok" ? <span className="text-accent">Online</span> : <span className="text-warn">Shutting down</span>) : <span className="text-danger">Unreachable</span>}
            </Row>
            <Row label="Authentication">Server-side bearer token (never sent to the browser)</Row>
            <Row label="API version">v1</Row>
          </dl>
          {!health.ok && <div className="mt-3"><ErrorState code={health.code} message={health.message} /></div>}
        </Panel>

        <Panel title="Dataset">
          {sites.ok ? (
            <dl className="divide-y divide-ink-800 text-sm">
              <Row label="Version"><Mono>{sites.data.dataset_version}</Mono></Row>
              <Row label="SHA-256"><span className="break-all"><Mono>{sites.data.dataset_sha256}</Mono></span></Row>
              <Row label="Enabled sites">{sites.data.total}</Row>
              <Row label="Categories">{categories.ok ? categories.data.items.length : "—"}</Row>
            </dl>
          ) : (
            <ErrorState code={sites.code} message={sites.message} />
          )}
        </Panel>

        <Panel title="Dashboard">
          <dl className="divide-y divide-ink-800 text-sm">
            <Row label="Application version"><Mono>{packageJson.version}</Mono></Row>
            <Row label="Deployment mode">Private single-operator dashboard</Row>
            <Row label="Usernames per scan">{limits.maxUsernames}</Row>
            <Row label="Max concurrency">{limits.maxConcurrency}</Row>
          </dl>
          <p className="mt-2 text-xs text-ink-400">
            These mirror the API&apos;s configured limits; the API stays authoritative and rejects anything above its own.
          </p>
        </Panel>

        <Panel title="Storage and operations">
          {status.ok ? (
            <dl className="divide-y divide-ink-800 text-sm">
              <Row label="Database">
                {mib(status.data.database.size_bytes)} of {mib(status.data.database.max_bytes)} (WAL {mib(status.data.database.wal_bytes)})
              </Row>
              <Row label="Accepting new scans">
                {status.data.database.storage_full ? <span className="text-danger">No: storage limit reached</span> : status.data.accepting_jobs ? "Yes" : <span className="text-warn">No: shutting down</span>}
              </Row>
              <Row label="Storage errors since start">
                <span className={status.data.database.storage_errors > 0 ? "text-warn" : undefined}>{status.data.database.storage_errors}</span>
              </Row>
              <Row label="Active scans / live streams">{status.data.active_jobs} / {status.data.sse_streams}</Row>
              <Row label="Failed / interrupted scans">
                {status.data.jobs_by_state.failed ?? 0} / {status.data.jobs_by_state.interrupted ?? 0}
              </Row>
              <Row label="Last backup">
                {status.data.last_backup ? (
                  <>{status.data.last_backup.created_at} ({status.data.last_backup.jobs} scans)</>
                ) : (
                  <span className="text-warn">None recorded</span>
                )}
              </Row>
              <Row label="API version"><Mono>{status.data.version}</Mono></Row>
            </dl>
          ) : status.code === "forbidden" ? (
            <Notice tone="info">
              Operator status is off for this dashboard&apos;s API key. List its principal in{" "}
              <Mono>USERNAME_INTEL_OPERATOR_PRINCIPALS</Mono> on the API to show storage, backup and
              job health here, or use <Mono>username-intel db status</Mono> on the API host.
            </Notice>
          ) : (
            <ErrorState code={status.code} message={status.message} />
          )}
        </Panel>

        <Panel title="Sessions">
          <dl className="divide-y divide-ink-800 text-sm">
            <Row label="Session lifetime">{config.UI_SESSION_HOURS} h, ends after {config.UI_SESSION_IDLE_MINUTES} min idle</Row>
            <Row label="Revocation">Server-side; a dashboard restart signs everyone out</Row>
            <Row label="Trusted proxy hops">{config.UI_TRUSTED_PROXY_HOPS}</Row>
          </dl>
          <div className="mt-3">
            <SignOutEverywhere />
          </div>
        </Panel>

        <Panel title="Identity model" className="lg:col-span-2">
          <p className="text-sm text-ink-200">
            Signing in here proves you are <em>the</em> dashboard operator (one password). The dashboard then
            calls the API as one API principal, using one token kept on the server. The API therefore sees
            every dashboard session as the same principal, and all sessions see the same jobs. This is not
            per-user identity or access control.
          </p>
        </Panel>

        <Panel title="Known limitations" className="lg:col-span-2">
          <ul className="list-inside list-disc space-y-1 text-sm text-ink-200">
            <li>Single process: the API and the dashboard each run as one process. Live progress and rate limits are in memory.</li>
            <li>Sessions live in the dashboard process&apos;s memory: a restart signs everyone out.</li>
            <li>Interrupted scans are kept but never resumed automatically.</li>
            <li>Opening a profile link contacts that site directly from your browser and reveals your IP address.</li>
            <li>A matching username is a lead to verify, never proof that an account belongs to a particular person.</li>
          </ul>
        </Panel>
      </div>
    </>
  );
}
