#!/usr/bin/env sh
# Supply-chain gate: every container base image is pinned by digest and every GitHub Action by a
# full 40-character commit SHA. Images built from this repository (username-intel-*) are exempt.
#   sh deploy/tests/check-pins.sh        (run from the repository root; CI runs it)
set -eu

bad=0
# FROM lines and compose image: keys (multi-stage aliases and local build names excluded)
for ref in $(grep -hE '^FROM ' deploy/*.Dockerfile deploy/tests/*.Dockerfile | awk '{print $2}') \
           $(grep -hE '^\s+image:' deploy/compose.yaml deploy/tests/*.yaml | awk '{print $2}'); do
  case "$ref" in
    username-intel-*) ;;
    *@sha256:????????????????????????????????????????????????????????????????) ;;
    *) echo "image not pinned by digest: $ref"; bad=1 ;;
  esac
done
for action in $(grep -hE '^\s+-?\s*uses:' .github/workflows/*.yml | sed -E 's/.*uses:\s*//; s/\s.*//'); do
  case "$action" in
    ./*) ;;
    *@????????????????????????????????????????)
      sha=${action##*@}
      printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' || { echo "action not pinned to a SHA: $action"; bad=1; } ;;
    *) echo "action not pinned to a SHA: $action"; bad=1 ;;
  esac
done
# images run inside workflow steps (e.g. gitleaks) must be pinned too
for ref in $(grep -hoE '[a-z0-9./-]+/[a-z0-9._/-]+(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{64})?' .github/workflows/*.yml | grep -E '^(ghcr\.io|docker\.io)/'); do
  case "$ref" in
    *@sha256:*) ;;
    *) echo "workflow image not pinned by digest: $ref"; bad=1 ;;
  esac
done
[ "$bad" -eq 0 ] && echo "all images and actions are pinned"
exit "$bad"
