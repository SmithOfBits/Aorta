#!/usr/bin/env bash
# Source this file (bash or zsh): . tools/host-env.sh
: "${AORTA_HOME:=${HOME:?HOME not set}/.local/share/aorta}"; export AORTA_HOME
_h="$AORTA_HOME/host"
_p="$AORTA_HOME/toolchain:$_h/root/usr/lib/llvm-21/bin:$_h/root/usr/bin"
if [ -d /usr/lib/llvm-21/bin ]; then _p="$_p:/usr/lib/llvm-21/bin"; fi
case ":${PATH:-}:" in *":$_p:"*) ;; *) export PATH="$_p${PATH:+:$PATH}" ;; esac
_l=""
for _d in "$_h/root/usr/lib/x86_64-linux-gnu" "$_h/root/usr/lib"; do
  [ -d "$_d" ] || continue
  case ":${LD_LIBRARY_PATH:-}:" in *":$_d:"*) continue ;; esac
  _l="${_l:+$_l:}$_d"
done
if [ -n "$_l" ]; then export LD_LIBRARY_PATH="$_l${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"; fi
if [ -d "$_h/root/usr/lib/x86_64-linux-gnu/qemu" ]; then : "${QEMU_MODULE_DIR:=$_h/root/usr/lib/x86_64-linux-gnu/qemu}"; export QEMU_MODULE_DIR; fi
if [ -f "$_h/root/etc/mtools.conf" ]; then : "${MTOOLSRC:=$_h/root/etc/mtools.conf}"; export MTOOLSRC; fi
if [ -s /usr/share/OVMF/OVMF_CODE_4M.fd ] && [ -s /usr/share/OVMF/OVMF_VARS_4M.fd ]; then
  : "${OVMF_CODE:=/usr/share/OVMF/OVMF_CODE_4M.fd}"; : "${OVMF_VARS:=/usr/share/OVMF/OVMF_VARS_4M.fd}"
else
  : "${OVMF_CODE:=$_h/root/usr/share/OVMF/OVMF_CODE_4M.fd}"; : "${OVMF_VARS:=$_h/root/usr/share/OVMF/OVMF_VARS_4M.fd}"
fi
export OVMF_CODE OVMF_VARS
if [ -d "$_h/qemu-data" ]; then : "${QEMU_DATA:=$_h/qemu-data}"
elif [ -d /usr/share/qemu ]; then : "${QEMU_DATA:=/usr/share/qemu}"
else : "${QEMU_DATA:=$_h/qemu-data}"; fi
export QEMU_DATA
unset _h _p _l _d
