#!/usr/bin/env bash
set -euo pipefail

VERSION=0.0.19 TAG="v$VERSION" COMMIT=2d107f137191b2c89b36998034017627a48fbf34
ARCHIVE="blood-${VERSION}-linux-x86_64.tar.gz"
ARCHIVE_SHA=1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8
BLOOD_SHA=64eca06fd298496edcc7b99600f6f7dbee20939b64cfa46b2c255155e76c573d
REPO=https://github.com/anomalyco/blood
ROOT="${AORTA_HOME:-${HOME:?HOME not set}/.local/share/aorta}"
TC="$ROOT/toolchain" SRC="$ROOT/blood" tmp=""

die() { printf 'setup-blood: %s\n' "$*" >&2; exit 1; }
cleanup() {
  local s=$?
  trap - EXIT
  if [ -n "$tmp" ] && [ -d "$tmp" ] && [ ! -L "$tmp" ]; then
    find -P "$tmp" -type d -exec chmod u+w {} + 2>/dev/null || true
    rm -rf -- "$tmp" || true
  fi
  exit "$s"
}
trap cleanup EXIT

check_tc() {
  local h v
  [ -f "$1/blood" ] && [ -x "$1/blood" ] && [ ! -L "$1/blood" ] || die "missing compiler: $1/blood"
  h="$(sha256sum "$1/blood")" || die "cannot hash compiler: $1/blood"
  [ "${h%% *}" = "$BLOOD_SHA" ] || die "unexpected compiler binary: $1/blood"
  [ -s "$1/std-store/sysroot.k2" ] || die "missing std-store: $1/std-store"
  v="$("$1/blood" --version 2>&1)" || die "cannot run $1/blood --version"
  [[ "$v" == *"$VERSION"* ]] || die "unexpected Blood version: $v"
}
check_src() {
  local d="$1" o
  [ -d "$d/.git" ] && [ ! -L "$d/.git" ] || die "unexpected source: $d"
  o="$(git -C "$d" remote get-url origin 2>/dev/null)" || die "source has no origin: $d"
  case "$o" in "$REPO" | "${REPO}.git") ;; *) die "unexpected source origin: $o" ;; esac
  [ "$(git -C "$d" rev-parse --verify HEAD 2>/dev/null)" = "$COMMIT" ] || die "source HEAD is not $COMMIT"
  [ "$(git -C "$d" rev-parse --verify "refs/tags/$TAG^{commit}" 2>/dev/null)" = "$COMMIT" ] || die "source tag $TAG is not $COMMIT"
  git -C "$d" diff --quiet && git -C "$d" diff --cached --quiet || die "source has local changes: $d"
}

[ "$#" -eq 0 ] || die "usage: $0"
[ "$(uname -sm)" = "Linux x86_64" ] || die "requires Linux x86_64"
for c in curl git tar sha256sum; do command -v "$c" >/dev/null || die "missing command: $c"; done
have_tc=0 have_src=0
if [ -e "$TC" ] || [ -L "$TC" ]; then check_tc "$TC"; have_tc=1; fi
if [ -e "$SRC" ] || [ -L "$SRC" ]; then check_src "$SRC"; have_src=1; fi
if [ "$have_tc" = 1 ] && [ "$have_src" = 1 ]; then echo "setup-blood: Blood $VERSION ready under $ROOT"; exit 0; fi

mkdir -p -- "$ROOT"
tmp="$(mktemp -d "$ROOT/.setup-blood.XXXXXX")"
if [ "$have_tc" = 0 ]; then
  mkdir -- "$tmp/tc"
  curl -fsSL "https://github.com/anomalyco/blood/releases/download/$TAG/$ARCHIVE" -o "$tmp/$ARCHIVE"
  h="$(sha256sum "$tmp/$ARCHIVE")" && [ "${h%% *}" = "$ARCHIVE_SHA" ] || die "archive SHA-256 mismatch: $ARCHIVE"
  tar -xzf "$tmp/$ARCHIVE" -C "$tmp/tc"
  check_tc "$tmp/tc"
  [ ! -e "$TC" ] && [ ! -L "$TC" ] || die "$TC appeared; refusing to overwrite"
  mv -nT -- "$tmp/tc" "$TC"
  [ ! -e "$tmp/tc" ] || die "$TC appeared; refusing to overwrite"
fi
if [ "$have_src" = 0 ]; then
  GIT_TERMINAL_PROMPT=0 git clone --quiet --depth 1 --branch "$TAG" "$REPO.git" "$tmp/src"
  check_src "$tmp/src"
  [ ! -e "$SRC" ] && [ ! -L "$SRC" ] || die "$SRC appeared; refusing to overwrite"
  mv -nT -- "$tmp/src" "$SRC"
  [ ! -e "$tmp/src" ] || die "$SRC appeared; refusing to overwrite"
fi
echo "setup-blood: Blood $VERSION ready under $ROOT"
