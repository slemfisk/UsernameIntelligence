#!/usr/bin/env bash
# Container integration test (Phase 9). Builds the real dashboard and Caddy setup plus a
# TEST-ONLY API image that scans only local HTTPS mock sites inside its container, then checks:
#   exposure, security headers, login through Caddy, live SSE through Caddy, graceful dashboard
#   drain mid-stream, reconnect with Last-Event-ID, API shutdown mid-scan, encrypted off-host
#   backup and a restore rehearsal into a separate location.
# No real site is contacted. Needs docker (compose v2) and node. Run from anywhere:
#   bash deploy/tests/integration.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/.."  # deploy/
export MSYS_NO_PATHCONV=1
export COMPOSE_PROJECT_NAME=uintel-it
export HTTPS_PORT=${HTTPS_PORT:-9443} HTTP_PORT=${HTTP_PORT:-9080}
C=(docker compose -f compose.yaml -f tests/compose.devstack.yaml)
work=$(mktemp -d)
# files that native tools (curl.exe on Windows) open themselves need host paths, because path
# conversion is off for docker's sake (not /dev/null either: a native curl can't open it)
passed=0

hostpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi; }
sink="$(hostpath "$work")/discarded"
ok() { passed=$((passed + 1)); echo "  ok   $*"; }
fail() { echo "  FAIL $*" >&2; "${C[@]}" logs --tail 40 >&2 || true; exit 1; }
cleanup() {
  "${C[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -f api.env web.env
  rm -rf "$work"
}
trap cleanup EXIT
rand() { head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 48; }
api_py() { "${C[@]}" exec -T -e T="$IT_TOKEN" api python -c "$1"; }
new_job() {
  api_py "
import json, os, urllib.request
body = json.dumps({'usernames': ['alice', 'bob', 'octocat', 'carol', 'dave'], 'concurrency': 1}).encode()
req = urllib.request.Request('http://127.0.0.1:8000/api/v1/jobs', data=body, method='POST',
    headers={'Authorization': 'Bearer ' + os.environ['T'], 'Content-Type': 'application/json'})
print(json.load(urllib.request.urlopen(req))['id'])"
}
job_state() {
  api_py "
import json, os, urllib.request
req = urllib.request.Request('http://127.0.0.1:8000/api/v1/jobs/$1', headers={'Authorization': 'Bearer ' + os.environ['T']})
print(json.load(urllib.request.urlopen(req))['state'])"
}
login() {
  curl -sk -c "$jar" -o "$sink" -w '%{http_code}' -X POST "$B/api/auth/login" \
    -H "Origin: $B" -H 'Content-Type: application/json' --data "{\"password\":\"$password\"}"
}

# --- throwaway secrets (never committed: the env files are removed on exit) -----------------
IT_TOKEN=$(rand)
export IT_TOKEN
secret=$(rand)
password="integration-$(rand | head -c 16)"
hash=$(printf '%s' "$password" | node ../web/scripts/hash-password.mjs)
{
  echo "USERNAME_INTEL_API_KEYS=dashboard:$IT_TOKEN"
  echo "USERNAME_INTEL_OPERATOR_PRINCIPALS=dashboard"
} > api.env
{
  echo "UI_API_TOKEN=$IT_TOKEN"
  echo "UI_SESSION_SECRET=$secret"
  echo "UI_PASSWORD_HASH='$hash'"
  echo "UI_PUBLIC_ORIGIN=https://localhost:$HTTPS_PORT"
} > web.env
chmod 600 api.env web.env
B="https://localhost:$HTTPS_PORT"
jar="$(hostpath "$work")/cookies"

echo "== build and start (waits for every health check)"
"${C[@]}" up -d --build --wait --wait-timeout 600 >/dev/null 2>&1 || fail "stack did not become healthy"
ok "api, web and proxy healthy (startup order via health checks)"

# Caddy has no health check: wait until it serves TLS and reaches the dashboard
for _ in $(seq 1 60); do
  [ "$(curl -sk -o "$sink" -w '%{http_code}' "$B/api/live" || true)" = 200 ] && break
  sleep 1
done

echo "== exposure and headers"
published() { docker ps --filter "id=$("${C[@]}" ps -q "$1")" --format '{{.Ports}}' | grep -q -- '->'; }
if published api; then fail "API port is published"; fi
if published web; then fail "dashboard port is published"; fi
published proxy || fail "Caddy publishes nothing"
ok "only Caddy publishes ports"
headers=$(curl -sk -D - -o "$sink" "$B/login") || fail "dashboard unreachable through Caddy at $B"
grep -qi '^strict-transport-security: max-age=31536000' <<<"$headers" || fail "HSTS missing"
grep -qi "^content-security-policy:.*'nonce-" <<<"$headers" || fail "nonce CSP missing"
if grep -qi "^content-security-policy:.*script-src[^;]*unsafe-inline" <<<"$headers"; then
  fail "inline scripts allowed"
fi
ok "HSTS and nonce-based CSP"
[ "$(login)" = 200 ] || fail "login through Caddy failed"
ok "login through Caddy"

echo "== live progress through Caddy, then a dashboard restart mid-stream"
job=$(new_job | tr -dc '0-9a-f') || fail "could not create a scan"
curl -skN -b "$jar" "$B/api/jobs/$job/events" > "$work/sse1.txt" 2>/dev/null &
reader=$!
for _ in $(seq 1 60); do grep -q '^event: progress' "$work/sse1.txt" && break; sleep 0.5; done
grep -q '^event: progress' "$work/sse1.txt" || fail "no live progress through Caddy"
ok "SSE progress arrives through Caddy and the BFF relay"
started=$(date +%s)
"${C[@]}" stop -t 15 web >/dev/null 2>&1
took=$(( $(date +%s) - started ))
for _ in $(seq 1 20); do kill -0 "$reader" 2>/dev/null || break; sleep 0.5; done
if kill -0 "$reader" 2>/dev/null; then kill "$reader"; fail "the SSE client was left hanging"; fi
[ "$took" -lt 10 ] || fail "dashboard took ${took}s to stop: the drain did not finish"
"${C[@]}" logs web | grep -q '"event":"dashboard.draining"' || fail "no draining audit event"
ok "dashboard drained in ${took}s and ended the open stream cleanly"
[ "$(job_state "$job")" = running ] || fail "the scan did not keep running while the dashboard was down"
ok "the scan kept running in the API"
last=$(grep '^id: ' "$work/sse1.txt" | tail -1 | cut -d' ' -f2 | tr -dc '0-9')
api_run() { docker inspect -f '{{.Id}} {{.State.StartedAt}}' "$("${C[@]}" ps -q api)"; }
api_before=$(api_run)
# --no-deps: some Compose versions recreate the `api` dependency on `up web`, and a stopping
# API records running scans as cancelled (hosted CI run 46452097112)
"${C[@]}" up -d --wait --no-deps web >/dev/null 2>&1 || fail "dashboard did not come back"
[ "$(api_run)" = "$api_before" ] || fail "restarting the dashboard also restarted the API"
[ "$(login)" = 200 ] || fail "login after restart failed"  # sessions end on restart by design
curl -skN -m 90 -b "$jar" -H "Last-Event-ID: $last" "$B/api/jobs/$job/events" > "$work/sse2.txt" || true
first=$(grep '^id: ' "$work/sse2.txt" | head -1 | cut -d' ' -f2 | tr -dc '0-9')
[ -n "$first" ] && [ "$first" -gt "$last" ] || fail "reconnect did not resume after event $last"
if ! grep -q '^event: job_completed' "$work/sse2.txt"; then
  # event names and the final state only: frames carry usernames and site results
  echo "  resumed stream events: $(grep '^event: ' "$work/sse2.txt" | cut -d' ' -f2 | uniq -c | tr -s ' \n' ' ')" >&2
  echo "  last frame: $(grep -E '^(id|event): ' "$work/sse2.txt" | tail -2 | tr '\n' ' ')" >&2
  echo "  job state now: $(job_state "$job" 2>&1)" >&2
  fail "the resumed stream did not reach completion"
fi
ok "reconnect resumed after event $last and reached completion"

echo "== API shutdown mid-scan"
job2=$(new_job | tr -dc '0-9a-f') || fail "could not create the second scan"
sleep 3
"${C[@]}" stop -t 20 api >/dev/null 2>&1
code=$(docker inspect -f '{{.State.ExitCode}}' "$("${C[@]}" ps -aq api)")
[ "$code" = 0 ] || fail "API exited with $code"
"${C[@]}" up -d --wait api >/dev/null 2>&1 || fail "API did not come back"
[ "$(job_state "$job2")" = cancelled ] || fail "the interrupted scan was not recorded as cancelled"
ok "API stopped cleanly (exit 0) and recorded the running scan as cancelled"

echo "== encrypted off-host backup and restore rehearsal"
docker build -q -t uintel-age:test -f tests/age.Dockerfile tests >/dev/null || fail "age helper image"
docker run --rm uintel-age:test age-keygen > "$work/key.txt" 2>/dev/null
recipient=$(grep -o 'age1[0-9a-z]*' "$work/key.txt" | head -1)
export AGE="docker run --rm -i -v $(hostpath "$work"):/w:ro uintel-age:test age"
export COMPOSE="${C[*]}"
backup_out=$(AGE_RECIPIENT="$recipient" sh ./backup.sh "$work/backups" 2>&1) || fail "backup.sh: $backup_out"
file=$(ls "$work"/backups/*.age)
head -c 30 "$file" | grep -q 'age-encryption.org' || fail "the backup is not age-encrypted"
if grep -q 'SQLite format' "$file"; then fail "plaintext SQLite inside the encrypted file"; fi
[ -z "$("${C[@]}" exec -T api ls /data/backups)" ] || fail "a plaintext copy was left in the volume"
ok "backup is encrypted, integrity-checked, and no plaintext copy remains"
jobs_in_backup=$(grep -o '[0-9]* jobs' <<<"$backup_out" | head -1)
rehearsal=$(AGE_IDENTITY=/w/key.txt sh ./restore.sh --rehearse "$file" 2>&1) || fail "restore.sh: $rehearsal"
grep -q 'integrity ok' <<<"$rehearsal" || fail "restore rehearsal failed"
grep -q "$jobs_in_backup" <<<"$rehearsal" || fail "restored copy has different counts ($jobs_in_backup)"
ok "restore rehearsal into a separate path: integrity ok, $jobs_in_backup"

echo "integration test: $passed checks passed"
