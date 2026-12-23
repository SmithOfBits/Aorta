#!/usr/bin/env bash
# Build a fresh, deterministic FAT32 EFI System Partition image for Aorta.
# Only regular files are used; no host mounts or block devices.
set -euo pipefail

SIZE=$((64 * 1024 * 1024))
EPOCH=315532800 # 1980-01-01T00:00:00Z
FIXED_TIME="@$EPOCH"

usage() {
  printf 'usage: %s OUT.img BOOTX64.EFI [aorta.elf]\n' "${0##*/}" >&2
}

die() {
  printf 'image.sh: %s\n' "$*" >&2
  exit 1
}

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
  usage
  exit 2
fi

out=$1
boot=$2
elf=${3:-}

# PATH supplies mkfs.fat/mcopy (via tools/host-env.sh or the system).
export MTOOLS_SKIP_CHECK=1
export TZ=UTC
export SOURCE_DATE_EPOCH=$EPOCH
if [ -z "${MTOOLSRC:-}" ]; then
  export MTOOLSRC=/dev/null
fi

for tool in mkfs.fat mcopy truncate mktemp realpath; do
  command -v "$tool" >/dev/null 2>&1 || die "required command not found in PATH: $tool"
done

# Validate input and output paths before creating any files.
if [ -L "$out" ]; then
  die "refusing to overwrite symlink: $out"
fi
if [ -e "$out" ] && [ ! -f "$out" ]; then
  die "refusing to overwrite non-regular file: $out"
fi
case "$out" in
  ''|*/) die "output path must name a file: $out" ;;
esac

if [ ! -f "$boot" ] || [ ! -r "$boot" ]; then
  die "boot application is not a readable regular file: $boot"
fi
boot=$(realpath -- "$boot")

if [ -n "$elf" ]; then
  if [ ! -f "$elf" ] || [ ! -r "$elf" ]; then
    die "kernel ELF is not a readable regular file: $elf"
  fi
  elf=$(realpath -- "$elf")
fi

out_dir=$(dirname -- "$out")
mkdir -p -- "$out_dir" || die "cannot create output directory: $out_dir"
out_dir=$(cd -- "$out_dir" && pwd -P)
out="$out_dir/$(basename -- "$out")"

if [ -e "$out" ]; then
  if [ ! -f "$out" ] || [ -L "$out" ]; then
    die "refusing to overwrite non-regular file or symlink: $out"
  fi
  if [ "$out" -ef "$boot" ]; then
    die "output path is the boot application: $out"
  fi
  if [ -n "$elf" ] && [ "$out" -ef "$elf" ]; then
    die "output path is the kernel ELF: $out"
  fi
fi

work=""
img=""
cleanup() {
  local status=$?
  trap - EXIT
  if [ -n "$img" ] && [ -f "$img" ] && [ ! -L "$img" ]; then
    rm -f -- "$img" || true
  fi
  if [ -n "$work" ] && [ -d "$work" ] && [ ! -L "$work" ]; then
    chmod -R u+w -- "$work" 2>/dev/null || true
    rm -rf -- "$work" || true
  fi
  exit "$status"
}
trap cleanup EXIT

work=$(mktemp -d "${TMPDIR:-/tmp}/aorta-image.XXXXXX") || die "cannot create staging directory"
img=$(mktemp "$out_dir/.$(basename -- "$out").tmp.XXXXXX") || die "cannot create temporary image"

# Stage a fixed-timestamp tree; recursive mcopy -s -m preserves both file
# and the EFI and EFI/BOOT directory timestamps from this staged tree.
mkdir -p -- "$work/EFI/BOOT"
cp -- "$boot" "$work/EFI/BOOT/BOOTX64.EFI" || die "cannot stage boot application"
touch -d "$FIXED_TIME" -- "$work" "$work/EFI" "$work/EFI/BOOT" "$work/EFI/BOOT/BOOTX64.EFI" ||
  die "cannot set staging timestamps"

if [ -n "$elf" ]; then
  cp -- "$elf" "$work/aorta.elf" || die "cannot stage kernel ELF"
  touch -d "$FIXED_TIME" -- "$work/aorta.elf" || die "cannot set staging timestamps"
fi

truncate -s "$SIZE" -- "$img" || die "cannot size temporary image"
mkfs.fat --invariant -F 32 -S 512 -n AORTA "$img" >/dev/null || die "mkfs.fat failed"
mcopy -s -m -i "$img" "$work/EFI" ::/ || die "mcopy failed to install EFI tree"
if [ -n "$elf" ]; then
  mcopy -m -i "$img" "$work/aorta.elf" ::/aorta.elf ||
    die "mcopy failed to install /aorta.elf"
fi

chmod 0644 -- "$img" || die "cannot set image permissions"

# Re-check the destination before atomically replacing it.
if [ -L "$out" ] || { [ -e "$out" ] && [ ! -f "$out" ]; }; then
  die "refusing to overwrite non-regular file or symlink: $out"
fi
mv -fT -- "$img" "$out" || die "cannot install image: $out"
img=""

printf 'image.sh: wrote %s (%s bytes)\n' "$out" "$SIZE"
