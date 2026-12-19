#!/usr/bin/env bash
# On an Ubuntu runner, bootstrap the same standalone compiler we use locally.
set -euo pipefail
cd "$(dirname "$0")"
version=$(sed 's/^leanprover\/lean4:v//' lean-toolchain)
if ! lean --version 2>/dev/null | grep -Fq "version $version,"; then
  if [[ "$(uname -sm)" != "Linux x86_64" ]]; then
    echo "Install $(cat lean-toolchain) with elan or put its lean binary on PATH." >&2
    exit 1
  fi
  # Use the build volume, since /tmp is often backed by limited RAM.
  mkdir -p ../target
  temp=$(mktemp -d "$PWD/../target/lean.XXXXXXXX")
  trap 'rm -rf "$temp"' EXIT
  archive="lean-${version}-linux.tar.zst"
  curl --fail --location --retry 3 --proto '=https' --proto-redir '=https' \
    "https://github.com/leanprover/lean4/releases/download/v${version}/${archive}" -o "$temp/$archive"
  echo "6fe3ce97a58f44e2b3567d455b994eacec5bfe9ae7774f2a573444480ba813fe  $temp/$archive" | sha256sum -c -
  root="lean-${version}-linux"
  tar --zstd -C "$temp" -xf "$temp/$archive" --wildcards \
    "$root/bin/lean" "$root/lib/lean/*.so" "$root/lib/lean/*.olean"
  export PATH="$temp/$root/bin:$PATH"
fi
lean --version
python3 ../tests/lean-conformance.py
