#!/usr/bin/env bash
# Provision user-local host tools on Ubuntu 26.04 (no sudo): system tools win;
# otherwise apt-get download + dpkg-deb -x into $AORTA_HOME/host/root.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
. "$here/host-env.sh"
die() { printf 'setup-host: %s\n' "$*" >&2; exit 1; }
[ "$#" -eq 0 ] || die "usage: $0"
[ "$(uname -sm)" = "Linux x86_64" ] || die "requires Linux x86_64"

H="$AORTA_HOME/host"; T="$H/root"; QD="$H/qemu-data"
SYS=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
QEMU=(qemu-system-x86 qemu-system-common qemu-system-data seabios ipxe-qemu
      libaio1t64 libcacard0 libdaxctl1 libfdt1 libmpathcmd0 libmpathpersist0
      libmultipath0 libndctl6 libpmem1 librdmacm1t64 libslirp0 libusbredirparser1t64)
GUI=(qemu-system-gui qemu-system-modules-opengl libvirglrenderer1)
OVMF=(ovmf-generic); MT=(mtools); LLD=(lld-21)

sys_q() { PATH="$SYS" qemu-system-x86_64 --version >/dev/null 2>&1 && PATH="$SYS" qemu-system-x86_64 -display help 2>&1 | grep -Eq '^(gtk|sdl)$'; }
sys_o() { [ -s /usr/share/OVMF/OVMF_CODE_4M.fd ] && [ -s /usr/share/OVMF/OVMF_VARS_4M.fd ]; }
sys_m() { PATH="$SYS" mcopy --version >/dev/null 2>&1 && PATH="$SYS" command -v mformat >/dev/null 2>&1; }
sys_l() { PATH="$SYS:/usr/lib/llvm-21/bin" sh -c 'ld.lld --version 2>&1 | grep -q "LLD 21" && lld-link --version 2>&1 | grep -q "LLD 21"'; }

pkgs=()
if ! sys_q; then
  [ -x "$T/usr/bin/qemu-system-x86_64" ] || pkgs+=("${QEMU[@]}")
  [ -f "$T/usr/lib/x86_64-linux-gnu/qemu/ui-gtk.so" ] && [ -f "$T/usr/lib/x86_64-linux-gnu/qemu/ui-sdl.so" ] || pkgs+=("${GUI[@]}")
fi
sys_o || { [ -s "$T/usr/share/OVMF/OVMF_CODE_4M.fd" ] && [ -s "$T/usr/share/OVMF/OVMF_VARS_4M.fd" ]; } || pkgs+=("${OVMF[@]}")
sys_m || [ -x "$T/usr/bin/mtools" ] || pkgs+=("${MT[@]}")
sys_l || { [ -x "$T/usr/lib/llvm-21/bin/ld.lld" ] && [ -x "$T/usr/lib/llvm-21/bin/lld-link" ]; } || pkgs+=("${LLD[@]}")

if [ "${#pkgs[@]}" -gt 0 ]; then
  . /etc/os-release 2>/dev/null || true
  [ "${ID:-}" = ubuntu ] && [ "${VERSION_ID:-}" = 26.04 ] || die "local packages require Ubuntu 26.04"
  for c in apt-get dpkg-deb; do command -v "$c" >/dev/null || die "missing command: $c"; done
  printf 'setup-host: downloading %s packages...\n' "${#pkgs[@]}"
  mkdir -p -- "$H/debs" "$T"
  tmp="$(mktemp -d "$H/.setup-host.XXXXXX")"
  trap 'rm -rf -- "${tmp:-}"' EXIT
  ( cd "$tmp" && apt-get download -qq "${pkgs[@]}" ) || die "apt-get download failed"
  for d in "$tmp"/*.deb; do [ -f "$d" ] || die "no packages downloaded"; dpkg-deb -x "$d" "$T"; done
  mv -f -- "$tmp"/*.deb "$H/debs/"
  rm -rf -- "$tmp"; tmp=""; trap - EXIT
fi

if [ -d "$T/usr/share/qemu" ] && { [ ! -d "$QD" ] || [ ! -f "$QD/bios-256k.bin" ] || [ ! -d "$QD/keymaps" ]; }; then
  mkdir -p -- "$QD"
  for d in "$T"/usr/share/qemu/* "$T"/usr/share/seabios/*; do
    [ -e "$d" ] || continue
    ln -sfn -- "$(realpath -- "$d")" "$QD/${d##*/}"
  done
fi

. "$here/host-env.sh"
if [ -d "$QD" ]; then export QEMU_DATA="$QD"; fi
for t in qemu-system-x86_64 ld.lld lld-link mcopy mformat; do command -v "$t" >/dev/null || die "missing on PATH: $t"; done
qemu-system-x86_64 --version >/dev/null 2>&1 || die "qemu-system-x86_64 --version failed"
mcopy --version >/dev/null 2>&1 || die "mcopy --version failed"
ld.lld --version 2>&1 | grep -q 'LLD 21' || die "ld.lld is not LLD 21"
lld-link --version 2>&1 | grep -q 'LLD 21' || die "lld-link is not LLD 21"
[ -s "$OVMF_CODE" ] && [ -s "$OVMF_VARS" ] || die "OVMF files missing"
[ -d "$QEMU_DATA" ] || die "QEMU_DATA missing: $QEMU_DATA"
if ! qemu-system-x86_64 -display help 2>/dev/null | grep -Eq '^(gtk|sdl)$'; then
  printf 'setup-host: warning: no GTK/SDL backend; headless only\n' >&2
fi
printf 'setup-host: ready (AORTA_HOME=%s)\n' "$AORTA_HOME"
