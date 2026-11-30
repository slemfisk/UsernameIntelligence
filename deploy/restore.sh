#!/usr/bin/env sh
# Restore an encrypted backup made by backup.sh.
#
#   AGE_IDENTITY=/path/to/identity.txt sh restore.sh --rehearse BACKUP.db.age   # safe, any time
#   AGE_IDENTITY=/path/to/identity.txt sh restore.sh --apply    BACKUP.db.age   # replaces the DB
#
# --rehearse: decrypts into the API container's tmpfs, verifies it, restores it into a SEPARATE
#   scratch path and prints its job/result/event counts. The live database is never touched.
# --apply: verifies, stops the API, replaces the live database (stale WAL/SHM removed), starts
#   the API again. Jobs that were running in the backup come back as "interrupted".
# The decrypted copy only ever lives inside the container (tmpfs or the data volume).
set -eu

mode=${1:?usage: AGE_IDENTITY=... sh restore.sh --rehearse|--apply BACKUP.age}
file=${2:?usage: AGE_IDENTITY=... sh restore.sh --rehearse|--apply BACKUP.age}
: "${AGE_IDENTITY:?set AGE_IDENTITY to the age identity (private key) file}"
AGE=${AGE:-age}
COMPOSE=${COMPOSE:-docker compose}

if [ -f "$file.sha256" ] && command -v sha256sum >/dev/null 2>&1; then
  sha256sum -c "$file.sha256"
fi

case "$mode" in
  --rehearse)
    $AGE -d -i "$AGE_IDENTITY" < "$file" | $COMPOSE exec -T api sh -c 'umask 077; cat > /tmp/candidate.db'
    $COMPOSE exec -T api username-intel db check --database /tmp/candidate.db
    $COMPOSE exec -T api sh -c 'rm -rf /tmp/restore-rehearsal'
    $COMPOSE exec -T api username-intel db restore /tmp/candidate.db --database /tmp/restore-rehearsal/username-intel.db
    $COMPOSE exec -T api rm -rf /tmp/candidate.db /tmp/restore-rehearsal
    ;;
  --apply)
    $AGE -d -i "$AGE_IDENTITY" < "$file" | $COMPOSE exec -T api sh -c 'umask 077; cat > /data/restore-candidate.db'
    $COMPOSE exec -T api username-intel db check --database /data/restore-candidate.db
    $COMPOSE stop api
    $COMPOSE run --rm --no-deps api username-intel db restore /data/restore-candidate.db --force
    $COMPOSE run --rm --no-deps api rm -f /data/restore-candidate.db
    $COMPOSE up -d api
    ;;
  *)
    echo "mode must be --rehearse or --apply" >&2
    exit 2
    ;;
esac
