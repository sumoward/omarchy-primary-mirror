#!/bin/bash
set -euo pipefail

root=$(realpath -- "$(dirname -- "${BASH_SOURCE[0]}")")
config=${XDG_CONFIG_HOME:-$HOME/.config}
bin=$HOME/.local/bin/omarchy-primary-mirror
program=$HOME/.local/share/omarchy-primary-mirror/omarchy-primary-mirror
plugin=sumoward.primary-mirror

"$root/omarchy-primary-mirror" stop >/dev/null 2>&1 || true

if [[ -L $bin && $(readlink -- "$bin") == "$program" ]]; then
  rm -f -- "$bin" "$program"
  rmdir -- "${program%/*}" 2>/dev/null || true
fi

if [[ -e $config/omarchy/plugins/$plugin ]]; then
  omarchy plugin remove "$plugin" --yes
fi

printf 'Removed Primary Mirror. Your configuration under %s/omarchy/primary-mirror was kept.\n' "$config"
