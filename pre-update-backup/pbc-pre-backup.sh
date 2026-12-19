#!/usr/bin/env bash
set -Eeuo pipefail

application="${PRE_UPDATE_BACKUP_APPLICATION:?Set PRE_UPDATE_BACKUP_APPLICATION in the PBC profile}"
config="${PRE_UPDATE_BACKUP_CONFIG:?Set PRE_UPDATE_BACKUP_CONFIG in the PBC profile}"
source_dir="$(realpath -e -- "${SOURCE_DIR:?Set SOURCE_DIR in the PBC profile}")"
script_dir="$(dirname -- "${BASH_SOURCE[0]}")"
staging="$source_dir/pbc-pre-update-backup"

umask 077
if ! mkdir -m 700 -- "$staging"; then
    echo "Cannot reserve $staging. Check for an active backup or leftover staging data." >&2
    exit 1
fi

trap 'rm -rf -- "$staging"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
: > "$staging/.pbc-stage"

options=(--config "$config" --backup-root "$staging")
if [[ -n "${PRE_UPDATE_BACKUP_COMPOSE:-}" ]]; then
    options+=(--deployed-compose "$PRE_UPDATE_BACKUP_COMPOSE")
fi

python3 "$script_dir/pre_update_backup.py" "$application" "${options[@]}"
trap - EXIT
