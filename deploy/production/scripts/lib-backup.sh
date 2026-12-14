#!/usr/bin/env bash
# Shared by restore.sh and verify-backup.sh: open a backup folder written by backup.sh.
#   backup_open <folder>   checks the folder's SHA256SUMS, and for an encrypted backup
#                          (backup.tar.age) decrypts it with the age private key in
#                          BACKUP_AGE_IDENTITY into a private temp folder (mode 700, wiped on exit).
#                          Sets BACKUP_SRC to the folder holding the plain files, then checks them.
# Legacy plaintext folders (no backup.tar.age) are used in place.
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }

backup_open() {
  local src="$1"
  [[ -d "$src" ]] || { echo "No such backup folder: $src" >&2; return 1; }
  (cd "$src" && sha256 -c SHA256SUMS)
  if [[ -f "$src/backup.tar.age" ]]; then
    : "${BACKUP_AGE_IDENTITY:?encrypted backup: set BACKUP_AGE_IDENTITY to the age private key file (from offline storage)}"
    [[ -r "$BACKUP_AGE_IDENTITY" ]] || { echo "Cannot read $BACKUP_AGE_IDENTITY" >&2; return 1; }
    BACKUP_TMP="$(mktemp -d)"
    chmod 700 "$BACKUP_TMP"
    trap 'rm -rf "$BACKUP_TMP"' EXIT
    if command -v age > /dev/null; then
      age -d -i "$BACKUP_AGE_IDENTITY" < "$src/backup.tar.age" | tar -C "$BACKUP_TMP" -xf -
    else
      docker run --rm -i -v "$(cd "$(dirname "$BACKUP_AGE_IDENTITY")" && pwd)/$(basename "$BACKUP_AGE_IDENTITY"):/key:ro" \
        alpine:3.20 sh -c 'apk add -q --no-cache age > /dev/null && exec age -d -i /key' \
        < "$src/backup.tar.age" | tar -C "$BACKUP_TMP" -xf -
    fi
    BACKUP_SRC="$BACKUP_TMP"
    (cd "$BACKUP_SRC" && sha256 -c SHA256SUMS > /dev/null)
    echo "decrypted and checked $(ls "$BACKUP_SRC" | wc -l | tr -d ' ') files"
  else
    BACKUP_SRC="$src"
  fi
}
