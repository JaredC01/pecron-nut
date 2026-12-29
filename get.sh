#!/bin/bash
# Download the complete release as the current user. Only install.sh needs root.
install_release() (
    set -euo pipefail
    umask 077
    if [[ ! -t 1 ]] || ! (: <>/dev/tty) 2>/dev/null; then
        echo "Run this in an interactive terminal on the Pi." >&2
        exit 1
    fi

    version=v0.2.0
    repo=https://github.com/JaredC01/pecron-nut
    work=$(mktemp -d)
    work=$(cd "$work" && pwd -P)
    trap 'rm -rf -- "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    cd "$work"
    mkdir source

    echo "Downloading Pecron NUT $version..."
    curl -q -fsSL --proto '=https' "$repo/releases/download/$version/SHA256SUMS" -o SHA256SUMS
    curl -q -fsSL --proto '=https' "$repo/archive/refs/tags/$version.tar.gz" -o source.tar.gz
    tar -xzf source.tar.gz -C source --strip-components=1
    cd source

    echo "Verifying release files..."
    # Compare the entire sorted manifest so unexpected files also fail the check.
    unexpected=$(find . ! -type d ! -type f -print -quit)
    if [[ -n $unexpected || ! -f install.sh ]] ||
       ! find . -type f -printf '%P\0' | LC_ALL=C sort -z |
         xargs -0 -r sha256sum --binary -- | cmp -s ../SHA256SUMS -; then
        echo "Release verification failed. Installation stopped." >&2
        exit 1
    fi
    sudo bash ./install.sh </dev/tty
)

install_release
