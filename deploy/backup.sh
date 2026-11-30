#!/usr/bin/env sh
# Encrypted, WAL-consistent backup of the API database, written OFF the Docker volume.
#
#   AGE_RECIPIENT=age1... sh backup.sh /mnt/offhost-backups
#   BACKUP_KEEP=14 ...   keep only the 14 newest encrypted backups in DEST_DIR (default: all)
#
# Exit status is non-zero on ANY failure (set -eu): run it from a systemd timer with
# OnFailure= or cron with an alert on failure (docs/operations.md), never silently.
#
# 1. `username-intel db backup` inside the running API container: SQLite's online backup API
#    (committed WAL pages included), integrity-checked, owner-only. Never copy just the .db file.
# 2. `db check` verifies the copy once more (integrity_check + foreign_key_check).
# 3. The copy is streamed out of the container straight into `age` (public-key encryption): the
#    plaintext never touches the host's disk. Only the age RECIPIENT (public key) is needed here;
#    keep the identity (private key) offline, not on this host.
# 4. The plaintext copy inside the volume is deleted; a SHA-256 of the ciphertext is recorded.
# Move the .age file off the host (rsync, rclone, object storage) and test restores regularly
# (restore.sh --rehearse).
set -eu

dest_dir=${1:?usage: AGE_RECIPIENT=age1... sh backup.sh DEST_DIR}
: "${AGE_RECIPIENT:?set AGE_RECIPIENT to an age public key (age-keygen -y identity.txt)}"
AGE=${AGE:-age}
COMPOSE=${COMPOSE:-docker compose}

stamp=$(date -u +%Y%m%dT%H%M%SZ)
name="username-intel-$stamp.db"
inside="/data/backups/$name"
out="$dest_dir/$name.age"

mkdir -p "$dest_dir"
umask 077
$COMPOSE exec -T api username-intel db backup "$inside"
$COMPOSE exec -T api username-intel db check --database "$inside"
$COMPOSE exec -T api cat "$inside" | $AGE -r "$AGE_RECIPIENT" > "$out"
$COMPOSE exec -T api rm -f "$inside"
if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$out" > "$out.sha256"
fi
keep=${BACKUP_KEEP:-0}
if [ "$keep" -gt 0 ]; then
  # names carry a UTC timestamp, so a reverse name sort is newest first
  ls -1 "$dest_dir" | grep -E '^username-intel-[0-9]{8}T[0-9]{6}Z\.db\.age$' | sort -r |
    tail -n +"$((keep + 1))" | while IFS= read -r old; do
      rm -f "$dest_dir/$old" "$dest_dir/$old.sha256"
    done
fi
echo "encrypted backup: $out"
