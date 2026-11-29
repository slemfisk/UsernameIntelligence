#!/usr/bin/env node
// Prints a UI_PASSWORD_HASH value. The password is read from stdin (never argv, which would
// land in shell history and process listings).
//
//   npm run hash-password                    # scrypt N=2^15, r=8, p=1 (about 32 MiB, ~0.1 s)
//   npm run hash-password -- --cost 17       # N=2^17: 4x the work and memory per login
//
// The parameters are stored in the hash itself (scrypt$N$r$p$salt$hash), so raising --cost
// later only needs a new hash; verification accepts N from 2^10 to 2^20 and refuses more.
import { randomBytes, scrypt } from "node:crypto";
import { createInterface } from "node:readline";
import { parseArgs } from "node:util";

const { values } = parseArgs({ options: { cost: { type: "string", default: "15" } } });
const cost = Number(values.cost);
if (!Number.isInteger(cost) || cost < 15 || cost > 20) {
  console.error("--cost must be an integer from 15 to 20 (log2 of scrypt's N)");
  process.exit(2);
}
const N = 2 ** cost;
const r = 8;
const p = 1;

async function readPassword() {
  if (!process.stdin.isTTY) {
    let data = "";
    for await (const chunk of process.stdin) data += chunk;
    return data.replace(/\r?\n$/, "");
  }
  const rl = createInterface({ input: process.stdin, output: process.stdout, terminal: true });
  process.stdout.write("Operator password: ");
  rl._writeToOutput = () => {}; // don't echo
  const answer = await new Promise((resolve) => rl.question("", resolve));
  rl.close();
  process.stdout.write("\n");
  return answer;
}

const password = await readPassword();
if (password.length < 12) {
  console.error("Use at least 12 characters.");
  process.exit(1);
}
const salt = randomBytes(16);
const hash = await new Promise((resolve, reject) =>
  scrypt(password, salt, 32, { N, r, p, maxmem: 256 * N * r }, (err, key) => (err ? reject(err) : resolve(key))),
);
console.log(["scrypt", N, r, p, salt.toString("base64url"), hash.toString("base64url")].join("$"));
