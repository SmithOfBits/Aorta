#!/usr/bin/env bash
# Verify the Aorta toolchain and runtime environment.
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd -- "$repo"
# shellcheck source=/dev/null
source tools/host-env.sh

failures=0
ok() { printf 'ok   %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*" >&2; failures=$((failures + 1)); }

check_llvm21() {
  local name="$1" out
  if ! command -v "$name" >/dev/null 2>&1; then
    fail "missing: $name"
    return
  fi
  if ! out="$("$name" --version 2>&1)"; then
    fail "$name --version failed"
    return
  fi
  if [[ "$out" =~ (LLVM|clang|LLD)[[:space:]]+(version[[:space:]]+)?21\. ]]; then
    ok "$name (LLVM 21)"
  else
    fail "$name is not LLVM 21: ${out%%$'\n'*}"
  fi
}

check_cmd() {
  local name="$1"
  if command -v "$name" >/dev/null 2>&1; then
    ok "$name"
  else
    fail "missing: $name"
  fi
}

check_env_file() {
  local name="$1" path="${!1:-}"
  if [ -n "$path" ] && [ -r "$path" ] && [ -s "$path" ]; then
    ok "$name=$path"
  else
    fail "$name is not a readable non-empty file: ${path:-<unset>}"
  fi
}

for tool in opt llc llvm-extract llvm-link clang llvm-nm llvm-readobj llvm-objdump lld-link ld.lld; do
  check_llvm21 "$tool"
done
for tool in git nasm make qemu-system-x86_64 python3 mcopy mkfs.fat gdb; do
  check_cmd "$tool"
done

blood_pin='blood 0.0.19 (#5e13f0cd, store vintage #c0ae8ad1)'
if ! command -v blood >/dev/null 2>&1; then
  fail "missing: blood"
elif ! out="$(blood --version 2>&1)"; then
  fail "blood --version failed"
elif [[ "$out" == "$blood_pin" ]]; then
  ok "blood ($out)"
else
  fail "blood version mismatch: ${out%%$'\n'*} (expected $blood_pin)"
fi

check_env_file OVMF_CODE
check_env_file OVMF_VARS
if [ -n "${QEMU_DATA:-}" ] && [ -d "$QEMU_DATA" ]; then
  ok "QEMU_DATA=$QEMU_DATA"
else
  fail "QEMU_DATA is not a directory: ${QEMU_DATA:-<unset>}"
fi

if [ "$failures" -ne 0 ]; then
  printf 'doctor: FAILED (%d issue(s))\n' "$failures" >&2
  exit 1
fi
printf 'doctor: OK\n'
