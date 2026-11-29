#!/usr/bin/env node
// Builds the dashboard with sentinel secret values, then scans everything a browser can
// receive (.next/static and prerendered HTML/RSC payloads) for them. Exits non-zero on a hit.
import { spawnSync } from "node:child_process";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const SENTINELS = {
  UI_API_TOKEN: "SENTINEL_API_TOKEN_9f4c1e7a2b8d4c6e9f0a1b2c3d4e5f6a",
  UI_SESSION_SECRET: "SENTINEL_SESSION_SECRET_3a7b9c1d5e2f4a6b8c0d1e3f5a7b9c1d",
  UI_PASSWORD_HASH: "scrypt$32768$8$1$U0VOVElORUxTQUxU$U0VOVElORUxIQVNIX1ZBTFVFXzEyMzQ1Njc4OTA",
};

const env = { ...process.env, ...SENTINELS, NODE_ENV: "production", NEXT_TELEMETRY_DISABLED: "1" };
if (!process.argv.includes("--no-build")) {
  const nextBin = join("node_modules", "next", "dist", "bin", "next");
  const build = spawnSync(process.execPath, [nextBin, "build"], { stdio: "inherit", env });
  if (build.status !== 0) process.exit(build.status ?? 1);
}

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* files(path);
    else yield path;
  }
}

// The whole build output (minus the compiler cache): secrets are read from the environment at
// request time, so they must not appear in *any* build artifact, browser-visible or not.
const roots = [".next"];
const inScope = (p) => !p.includes(join(".next", "cache"));
let scanned = 0;
const hits = [];
for (const root of roots) {
  for (const path of files(root)) {
    if (!inScope(path)) continue;
    scanned += 1;
    const text = readFileSync(path, "latin1");
    for (const [name, value] of Object.entries(SENTINELS)) {
      if (text.includes(value)) hits.push(`${name} in ${path}`);
    }
    if (/NEXT_PUBLIC_[A-Z_]*(TOKEN|SECRET|PASSWORD|KEY)/.test(text)) hits.push(`NEXT_PUBLIC_ secret name in ${path}`);
  }
}
if (hits.length) {
  console.error(`SECRET LEAK: ${hits.length} hit(s)\n  ${hits.join("\n  ")}`);
  process.exit(1);
}
console.log(`ok: no secrets in ${scanned} build file(s)`);
