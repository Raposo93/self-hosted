#!/usr/bin/env bash
set -Eeuo pipefail

source_dir="$(realpath -e -- "${SOURCE_DIR:?Set SOURCE_DIR in the PBC profile}")"
staging="$source_dir/pbc-pre-update-backup"

if [[ -L "$staging" || ! -O "$staging" || ! -f "$staging/.pbc-stage" ]]; then
    echo "Cannot identify a PBC staging directory at $staging" >&2
    exit 1
fi

rm -rf -- "$staging"
