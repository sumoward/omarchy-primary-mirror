#!/bin/bash
set -euo pipefail

root=$(realpath -- "$(dirname -- "${BASH_SOURCE[0]}")")
config=${XDG_CONFIG_HOME:-$HOME/.config}
state=${XDG_STATE_HOME:-$HOME/.local/state}/omarchy/primary-mirror
bin=$HOME/.local/bin/omarchy-primary-mirror
program=$HOME/.local/share/omarchy-primary-mirror/omarchy-primary-mirror
plugin=sumoward.primary-mirror
mode=${1:-auto}

if [[ $mode == auto ]]; then
  if command -v omarchy-plugin-add >/dev/null || command -v omarchy >/dev/null; then
    mode=native
  elif [[ -f $config/waybar/config.jsonc ]]; then
    mode=waybar
  else
    mode=cli
  fi
fi

if [[ $# -gt 1 || ( $mode != native && $mode != waybar && $mode != cli ) ]]; then
  echo 'Usage: ./install.sh [native|waybar|cli]' >&2
  exit 2
fi

if [[ ( -e $bin || -L $bin ) && $(readlink -- "$bin" || true) != "$program" ]]; then
  printf 'Refusing to overwrite %s\n' "$bin" >&2
  exit 1
fi
if [[ ( -e $program || -L $program ) && ! -L $bin ]]; then
  printf 'Refusing to overwrite %s\n' "$program" >&2
  exit 1
fi

mkdir -p -- "${bin%/*}" "${program%/*}" "$state"
staged_program=$(mktemp -- "${program%/*}/.omarchy-primary-mirror.XXXXXX")
trap 'rm -f -- "$staged_program"' EXIT
install -m 0755 -- "$root/omarchy-primary-mirror" "$staged_program"
mv -fT -- "$staged_program" "$program"
trap - EXIT
if [[ ! -L $bin ]]; then
  ln -s -- "$program" "$bin"
fi

if [[ $mode == native ]]; then
  if [[ -e $config/omarchy/plugins/$plugin ]]; then
    omarchy plugin enable "$plugin"
  else
    omarchy plugin add "$root" --enable --yes
  fi
fi

printf 'Installed Primary Mirror (%s). Run %s --help for commands.\n' "$mode" "$bin"
