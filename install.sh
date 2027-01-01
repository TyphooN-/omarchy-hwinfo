#!/usr/bin/bash
# SPDX-License-Identifier: GPL-3.0-only
set -euo pipefail
umask 077

usage() {
  printf '%s\n' 'Usage: bash install.sh [--widget-only | --readers-only | --sampler-only | --build-package DIRECTORY]' \
    'By default, installs the Omarchy widget and its system sampler and memory timers.' \
    '--readers-only installs the package and enables both timers without Omarchy.' \
    '--sampler-only installs the package and enables just the power/clock timer without Omarchy.' \
    'All system install modes require administrator authorization during setup.'
}

fail() { printf 'hwinfo install: %s\n' "$*" >&2; exit 1; }

mode=full
out=
case ${1:-} in
  '') (( $# == 0 )) || { usage >&2; exit 2; } ;;
  --widget-only) (( $# == 1 )) || { usage >&2; exit 2; }; mode=widget ;;
  --readers-only) (( $# == 1 )) || { usage >&2; exit 2; }; mode=readers ;;
  --sampler-only) (( $# == 1 )) || { usage >&2; exit 2; }; mode=sampler ;;
  --build-package) (( $# == 2 )) && [[ -n $2 ]] || { usage >&2; exit 2; }; mode=build; out=$2 ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac
(( EUID != 0 )) || fail 'run as the desktop user, not under sudo'
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
id=typhoon.hwinfo
units=(omarchy-hwinfo-rapl.timer omarchy-hwinfo-memory.timer)
if ! version=$(jq -er --arg id "$id" 'select(.id==$id) | .version | strings' "$root/manifest.json") ||
   [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  fail 'invalid source manifest'
fi

work=
stage=
cleanup() {
  # Once an upgrade exchanges directories, stage is cleared so the backup stays.
  if [[ -n $stage ]]; then rm -rf -- "$stage"; fi
  if [[ -n $work ]]; then rm -rf -- "$work"; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

require() { command -v -- "$1" >/dev/null || fail "missing $1${2:+ ($2)}"; }

build_package() {
  require makepkg 'install Arch base-devel to build the sampler'
  require pacman
  work=$(mktemp -d -- "${TMPDIR:-/tmp}/omarchy-hwinfo-build.XXXXXX")
  mkdir -- "$work/packages" "$work/build" "$work/logs"
  install -m0644 -- "$root/packaging/arch/PKGBUILD" "$root/packaging/rapl-sampler.c" \
    "$root/packaging/memory-reader.c" "$root/packaging/umc-reader.c" "$root/packaging/record.h" \
    "$root/packaging/omarchy-hwinfo-rapl.service" "$root/packaging/omarchy-hwinfo-rapl.timer" \
    "$root/packaging/omarchy-hwinfo-memory.service" "$root/packaging/omarchy-hwinfo-memory.timer" \
    "$root/packaging/omarchy-hwinfo-rapl.conf" "$root/LICENSE" "$work/"
  (cd -- "$work"; PKGDEST="$work/packages" BUILDDIR="$work/build" SRCDEST="$work" \
    LOGDEST="$work/logs" makepkg --noconfirm --holdver)
  local -a files
  shopt -s nullglob
  files=("$work/packages/omarchy-hwinfo-rapl-$version-"*.pkg.tar.zst)
  shopt -u nullglob
  (( ${#files[@]} == 1 )) || fail "expected one sampler package for $version"
  archive=${files[0]}
  package_identity=$(pacman -Qp -- "$archive")
  [[ $package_identity == "omarchy-hwinfo-rapl $version-"* ]] || fail 'widget and package versions do not match'
}

activate_timers() {
  local unit
  sudo -- /usr/bin/systemctl enable --now "${units[@]}" || return 1
  for unit in "${units[@]}"; do
    systemctl is-enabled --quiet "$unit" || return 1
    systemctl is-active --quiet "$unit" && continue
    # systemd skips the memory timer on computers without a supported controller.
    [[ $unit == omarchy-hwinfo-memory.timer &&
       $(systemctl show --property=ConditionResult --value "$unit") == no ]] || return 1
  done
}

if [[ $mode == build ]]; then
  build_package
  mkdir -p -- "$out"
  destination="$out/${archive##*/}"
  [[ ! -e $destination && ! -L $destination ]] || fail "refusing to replace $destination"
  cp --no-clobber -- "$archive" "$destination"
  cmp -s -- "$archive" "$destination" || fail 'package copy did not match'
  printf 'Package: %s\n' "$(realpath -- "$destination")"
  exit 0
fi

install_readers() {
  require sudo
  require systemctl
  build_package
  printf '%s\n' 'Installing confined system readers. The sampler shares rounded package, core-domain and DRAM watts and clocks locally; raw counters stay protected.'
  if [[ $mode != sampler ]]; then
    printf '%s\n' 'The memory timer shares selected controller settings locally on supported Xeon and AMD K8 systems.'
  fi
  sudo -- /usr/bin/pacman -U -- "$archive"
  [[ $(pacman -Q -- omarchy-hwinfo-rapl) == "$package_identity" ]] || fail 'installed sampler package does not match the build'
  activate_timers || fail 'sampler package installed, but its timers are not enabled and active; widget unchanged'
}

if [[ $mode == readers ]]; then
  install_readers
  printf '%s\n' 'System readers installed. The memory timer starts only on candidate PCI layouts. No widget changes.'
  exit 0
fi

if [[ $mode == sampler ]]; then
  units=(omarchy-hwinfo-rapl.timer)
  install_readers
  printf '%s\n' 'Power and clock sampler enabled. No widget or memory timer changes requested.'
  exit 0
fi

require omarchy
require omarchy-shell
require flock
[[ ${HOME:-} == /* && $HOME != / ]] || fail 'expected an absolute desktop HOME'
# Follow the plugin directory used by Omarchy's add, update and registry commands.
config="$HOME/.config/omarchy"
plugins="$config/plugins"
target="$plugins/$id"
widget=(manifest.json SensorWidget.qml SensorPanel.qml Model.js collector.py dram-ics.tsv i18n/en.json)
pending_marker=.hwinfo-install-pending
mkdir -p -- "$plugins"
exec {lock}<"$plugins"
flock --nonblock "$lock" || fail 'another Hardware Sensors installer is running'
old=false
changed=false
register=true
if [[ -e $target || -L $target ]]; then
  [[ -d $target && ! -L $target && -O $target && -f $target/manifest.json && ! -L $target/manifest.json ]] &&
    jq -e --arg id "$id" '.id==$id' "$target/manifest.json" >/dev/null || fail "not a user-owned $id installation: $target"
  old=true
  register=false
  if [[ -f $target/$pending_marker && ! -L $target/$pending_marker ]]; then register=true; fi
fi
[[ $(omarchy-shell shell ping) == ok ]] || fail 'run this from the active Omarchy session'
for name in "${widget[@]}"; do
  if [[ ! -f $target/$name || -L $target/$name ]] || ! cmp -s -- "$root/$name" "$target/$name"; then
    changed=true
    break
  fi
done
if $changed; then
  if $old; then
    mv_help=$(mv --help)
    [[ $mv_help == *--exchange* && $mv_help == *--no-copy* ]] || fail 'upgrades require a current Arch coreutils'
  fi
  [[ $(stat -Lc %d -- "$config") == "$(stat -Lc %d -- "$plugins")" ]] ||
    fail 'plugin directory and backup must be on the same filesystem'
  stage=$(mktemp -d -- "$config/.hwinfo-backup.XXXXXX")
  for name in "${widget[@]}"; do install -Dm0644 -- "$root/$name" "$stage/$name"; done
  omarchy plugin validate "$stage"
  if $register; then : > "$stage/$pending_marker"; fi
fi

if [[ $mode == full ]]; then
  install_readers
fi

if $changed; then
  if $old; then
    backup=$stage
    # From here on, cleanup must not remove this directory: it could hold the old widget.
    stage=
    if ! mv --exchange --no-copy -T -- "$backup" "$target"; then
      fail "widget exchange failed; staged widget retained at $backup"
    fi
    printf 'Previous widget: %s\n' "$backup"
    # QML may cache nested components across reloadPlugins; retain existing bar placement.
    printf '%s\n' 'Restarting Omarchy shell to load the updated widget (applications stay open).'
    omarchy restart shell || fail 'widget files updated; run omarchy restart shell to load them'
  else
    mv --no-clobber -T -- "$stage" "$target"
    [[ ! -e $stage ]] || fail "another widget appeared at $target"
    stage=
  fi
fi
for name in "${widget[@]}"; do cmp -s -- "$root/$name" "$target/$name" || fail "installed $name differs from source"; done

widget_enabled() {
  omarchy plugin list --json | jq -e --arg id "$id" 'any(.[]; .id==$id and .enabled==true)' >/dev/null
}

if $register; then
  omarchy-shell shell rescanPlugins >/dev/null || fail 'could not scan plugins; rerun the installer to finish widget registration'
  discovered=false
  for (( attempt=0; attempt<40; ++attempt )); do
    if omarchy plugin list --json | jq -e --arg id "$id" 'any(.[]; .id==$id)' >/dev/null; then
      discovered=true
      break
    fi
    sleep 0.1
  done
  $discovered || fail "widget copied but not discovered: $target; rerun the installer to finish registration"
  if ! widget_enabled; then
    omarchy plugin enable "$id" --section right || fail 'widget enable failed; rerun the installer to finish registration'
    widget_enabled || fail 'widget was not enabled in the bar; rerun the installer to finish registration'
  fi
  rm -- "$target/$pending_marker"
elif ! widget_enabled; then
  # A layout reset and an intentional disable both remove the bar entry.
  printf 'Omarchy did not list Hardware Sensors on the bar. To show it, run: omarchy plugin enable %s\n' "$id" >&2
fi
printf 'Installed %s %s: %s\n' "$id" "$version" "$target"
