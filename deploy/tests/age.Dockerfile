# TEST-ONLY helper: the age file-encryption tool for deploy/tests/integration.sh on hosts
# without it. Operators install age on the host instead (see docs/operations.md).
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
RUN apk add --no-cache age
