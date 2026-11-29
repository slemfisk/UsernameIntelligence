#!/usr/bin/env node
// Runs Vitest with a normalized working directory. On Windows a lowercase drive letter
// ("d:\...", common in Git Bash and some terminals) makes Vitest load its own modules twice
// under different path spellings, and every test then fails with "failed to find the runner".
import { spawnSync } from "node:child_process";
import { join } from "node:path";

const cwd = process.cwd().replace(/^([a-z]):/, (_, drive) => `${drive.toUpperCase()}:`);
const bin = join(cwd, "node_modules", "vitest", "vitest.mjs");
const result = spawnSync(process.execPath, [bin, ...process.argv.slice(2)], { cwd, stdio: "inherit" });
process.exit(result.status ?? 1);
