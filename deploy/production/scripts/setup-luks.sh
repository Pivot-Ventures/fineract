#!/usr/bin/env bash
# Encryption at rest for the whole stack: put Docker's data (PostgreSQL, gateway SQLite, client
# documents, alerts data, Caddy keys) and the local backup folder on a LUKS2-encrypted disk.
# PostgreSQL has no transparent data encryption, so encryption is done at the disk level.
#
#   scripts/setup-luks.sh --device /dev/sdb                                   # dry run: prints every step
#   sudo scripts/setup-luks.sh --device /dev/sdb --i-understand-this-erases   # does it (ERASES /dev/sdb)
#
# Use a dedicated, empty data disk (cloud: attach a second volume). It will be mounted at
# /srv/encrypted with /var/lib/docker and /var/backups/pivot-sacco bind-mounted from it.
# Unlocking: at boot with a key file stored on the root disk (protects against a lost or
# decommissioned data disk or volume snapshot), or interactively with --passphrase-only (also protects
# against theft of the whole server, but someone must type the passphrase after every reboot).
# Keep the LUKS header backup and passphrase in the password manager — without them the data is gone.
set -euo pipefail

device="" confirm=false passphrase_only=false
mount_point=/srv/encrypted name=pivotdata keyfile=/etc/luks/pivotdata.key
while (($#)); do
  case "$1" in
    --device) device="${2:?}"; shift 2 ;;
    --i-understand-this-erases) confirm=true; shift ;;
    --passphrase-only) passphrase_only=true; shift ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
    *) echo "Unknown option $1" >&2; exit 1 ;;
  esac
done
[[ -n "$device" ]] || { echo "Refusing: pass --device /dev/<empty data disk>." >&2; exit 1; }

steps=(
  "systemctl stop docker docker.socket"
  "cryptsetup luksFormat --type luks2 --cipher aes-xts-plain64 --key-size 512 --pbkdf argon2id $device   # asks for the passphrase"
  "cryptsetup luksHeaderBackup $device --header-backup-file /root/$name-luks-header.img   # copy it OFF the server, then delete"
)
if ! $passphrase_only; then
  steps+=(
    "install -d -m 700 /etc/luks && dd if=/dev/urandom of=$keyfile bs=64 count=1 && chmod 400 $keyfile"
    "cryptsetup luksAddKey $device $keyfile"
    "echo '$name UUID=\$(blkid -s UUID -o value $device) $keyfile luks,discard' >> /etc/crypttab"
  )
else
  steps+=("echo '$name UUID=\$(blkid -s UUID -o value $device) none luks,discard' >> /etc/crypttab")
fi
steps+=(
  "cryptsetup open $device $name $($passphrase_only || echo "--key-file $keyfile")"
  "mkfs.ext4 -L $name /dev/mapper/$name"
  "install -d $mount_point && echo '/dev/mapper/$name $mount_point ext4 defaults,noatime 0 2' >> /etc/fstab && mount $mount_point"
  "install -d $mount_point/docker $mount_point/backups && rsync -aHAX /var/lib/docker/ $mount_point/docker/"
  "install -d /var/backups/pivot-sacco && rsync -aHAX /var/backups/pivot-sacco/ $mount_point/backups/"
  "echo '$mount_point/docker /var/lib/docker none bind 0 0' >> /etc/fstab && echo '$mount_point/backups /var/backups/pivot-sacco none bind 0 0' >> /etc/fstab"
  "mount /var/lib/docker && mount /var/backups/pivot-sacco"
  "systemctl start docker && (cd $(cd "$(dirname "$0")/.." && pwd) && docker compose up -d)"
  "cryptsetup status $name && lsblk -f $device   # verify: TYPE crypto_LUKS"
)

if ! $confirm; then
  echo "DRY RUN — nothing changed. These steps would ERASE $device and move Docker's data onto it:"
  for i in "${!steps[@]}"; do printf '%2d. %s\n' "$((i + 1))" "${steps[$i]}"; done
  echo "Old plaintext data under /var/lib/docker stays on the root disk: wipe it (or the whole old disk) after checking the stack runs."
  echo "Re-run as root with --i-understand-this-erases to execute."
  exit 0
fi

[[ $EUID -eq 0 ]] || { echo "Run as root (sudo)." >&2; exit 1; }
[[ -b "$device" ]] || { echo "$device is not a block device." >&2; exit 1; }
if lsblk -no MOUNTPOINT "$device" | grep -q .; then echo "$device (or a partition) is mounted; refusing." >&2; exit 1; fi
command -v cryptsetup > /dev/null || { echo "Install cryptsetup first (apt install cryptsetup)." >&2; exit 1; }
read -rp "Type the device name ($device) to ERASE it: " typed
[[ "$typed" == "$device" ]] || { echo "Not confirmed."; exit 1; }
for step in "${steps[@]}"; do
  echo "+ $step"
  bash -c "$step"
done
echo "Done. Store /root/$name-luks-header.img and the passphrase offline, then delete the header file here."
