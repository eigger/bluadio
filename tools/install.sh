#!/bin/sh
# Install or remove Bluadio for the current user. Needs a 64-bit Debian-based system
# with openssl, bluez, pipewire, pipewire-bin, wireplumber, libspa-0.2-bluetooth and
# mpv. Missing packages are installed with sudo only after you agree. Nothing else
# uses sudo.
# Paste one of these lines, with the address of the release you want:
#   curl -fsSL ADDRESS/install.sh | sh
#   curl -fsSL ADDRESS/install.sh | sh -s -- uninstall
# tools/installer.py fills in these lines when a release is packaged. Signed
# releases carry KEYS. An unsigned beta carries PIN, the one file it accepts:
# version, processor, size, unpacked size and SHA-256.
FEED=''
KEYS=''
PIN=''

say() { printf '%s\n' "$*"; }

fail() {
    printf 'Bluadio: %s\n' "$*" >&2
    exit 1
}

usage() {
    say 'Usage: install.sh [install [--enable-linger] | uninstall [--keep-data]]'
}

need() {
    for tool in "$@"; do
        command -v "$tool" >/dev/null 2>&1 ||
            fail "$tool is missing. No files changed. On Debian run: sudo apt install $tool"
    done
}

fetch() { # name, size limit
    curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 10 \
        --max-time 900 --max-filesize "$2" -o "$work/$1" "$FEED$1"
    case $? in
        0) ;;
        23) fail "Could not save $1. No files changed. Free some space in ${work%/*} or set TMPDIR to another folder." ;;
        *) fail "Could not download $1. No files changed. Check the internet connection and run the same line again." ;;
    esac
    [ "$(wc -c <"$work/$1")" -le "$2" ] || fail "$1 is too large. No files changed."
}

# Signed manifests are flat enough to read without jq or Python.
text() { printf '%s\n' "$2" | sed -n 's/.*"'"$1"'": *"\([^"]*\)".*/\1/p'; }
number() { printf '%s\n' "$2" | sed -n 's/.*"'"$1"'": *\([0-9][0-9]*\)[,} ].*/\1/p'; }
only() { printf '%s\n' "$2" | LC_ALL=C grep -Eqx "$1"; }

old_libc() { # needed version: true when this system is older
    libc=$(getconf GNU_LIBC_VERSION 2>/dev/null) || return 0
    libc=${libc#glibc }
    only '[0-9]+\.[0-9]+' "$1" && only '[0-9]+\.[0-9]+' "$libc" || return 0
    [ "${libc%%.*}" -lt "${1%%.*}" ] ||
        { [ "${libc%%.*}" -eq "${1%%.*}" ] && [ "${libc#*.}" -lt "${1#*.}" ]; }
}

verified() {
    # One file per key, so a release can be signed with either during a key change.
    printf '%s\n' "$KEYS" | awk -v base="$work/key" '
        /BEGIN PUBLIC KEY/ { n++ } n { print > (base n) }'
    for key in "$work"/key*; do
        openssl dgst -sha256 -verify "$key" -signature "$work/release.json.sig" \
            "$work/release.json" >/dev/null 2>&1 && return 0
    done
    return 1
}

signed_release() { # sets version, name, size, unpacked and sum
    need openssl awk
    fetch release.json 65536
    fetch release.json.sig 1024
    verified || fail 'The release signature is not valid. No files changed. Do not install from this source.'

    list=$(tr -d '\r\n' <"$work/release.json" | tr '{' '\n')
    head=$(printf '%s\n' "$list" | grep '"format"' | head -n 1)
    [ "$(number format "$head")" = 1 ] || fail 'Unknown release format. No files changed.'
    version=$(text version "$head")
    only '[0-9]+\.[0-9]+\.[0-9]+' "$version" ||
        fail 'The release list does not name a stable version. No files changed.'

    # Like the updater, take the first build that this system can run.
    printf '%s\n' "$list" | grep '"os": *"linux"' | grep "\"arch\": *\"$arch\"" >"$work/builds"
    asset='' glibc=''
    while read -r build; do
        glibc=$(text glibc "$build")
        old_libc "$glibc" && continue
        asset=$build
        break
    done <"$work/builds"
    if [ -z "$asset" ]; then
        [ -s "$work/builds" ] || fail "This release has no build for $arch. No files changed."
        fail "This system is too old. The release needs glibc $glibc. No files changed. Upgrade the OS first."
    fi
    name=$(text name "$asset") size=$(number size "$asset")
    unpacked=$(number unpacked "$asset") sum=$(text sha256 "$asset")
}

choose() { # sets version, name, size, unpacked and sum, or stops on an unsuitable system
    if [ -z "$FEED" ] || [ -z "$KEYS$PIN" ]; then
        fail 'There is no public release yet. No files changed.'
    fi
    need curl tar gzip sha256sum
    case $(uname -m) in
        aarch64) arch=arm64 ;;
        x86_64) arch=x86_64 ;;
        *) fail "This processor ($(uname -m)) is not supported. No files changed. Use a 64-bit OS on a 64-bit processor." ;;
    esac
    if [ -n "$PIN" ]; then
        read -r version built size unpacked sum <<EOF
$PIN
EOF
        [ "$built" = "$arch" ] || fail "This beta has no build for $arch. No files changed."
        only '[0-9]+\.[0-9]+\.[0-9]+b[0-9]+' "$version" ||
            fail 'Only a beta may be installed without a signature. No files changed.'
        name=bluadio-$version-linux-$arch.tar.gz
        say 'This beta is unsigned. Its checksum comes from the script you just downloaded.'
    else
        signed_release
    fi
    if ! only '[A-Za-z0-9][A-Za-z0-9._-]{0,127}' "$name" || ! only '[0-9a-f]{64}' "$sum" ||
        ! only '[1-9][0-9]{0,8}' "$size" || ! only '[1-9][0-9]{0,8}' "$unpacked"; then
        fail 'The release list is damaged. No files changed.'
    fi
}

download() { # leaves the checked program at $work/bluadio
    say "Downloading Bluadio $version for $arch"
    fetch "$name" "$size"
    if [ "$(sha256sum "$work/$name" | cut -d ' ' -f 1)" != "$sum" ]; then
        fail 'The download does not match the release. No files changed. Run the same line again.'
    fi
    # Only the program is written, and never to a path taken from the archive.
    tar -xOzf "$work/$name" bluadio >"$work/bluadio" 2>/dev/null
    [ "$(wc -c <"$work/bluadio")" -eq "$unpacked" ] ||
        fail 'Could not unpack the release. No files changed. Check free space in the temporary folder.'
    chmod 700 "$work/bluadio"
}

terminal() { (: </dev/tty) 2>/dev/null; }

find_missing() {
    missing=
    for package in openssl bluez pipewire pipewire-bin wireplumber libspa-0.2-bluetooth mpv; do
        case $(dpkg-query -W -f '${Status}' "$package" 2>/dev/null) in
            *' installed') ;;
            *) missing="$missing $package" ;;
        esac
    done
}

packages() {
    command -v dpkg-query >/dev/null 2>&1 ||
        fail 'Only Debian-based systems are supported. No files changed.'
    find_missing
    [ -z "$missing" ] && return
    wanted=$missing
    if ! terminal || ! command -v sudo >/dev/null 2>&1; then
        say 'Bluadio needs these system packages. Install them, sign in again and rerun the same line.' >&2
        say "  sudo apt install$wanted" >&2
        fail 'No files changed.'
    fi
    say "Bluadio needs these system packages:$wanted"
    say 'They stay installed if you remove Bluadio later.'
    printf 'Install them now with sudo? [y/N] '
    answer=
    read -r answer </dev/tty
    case $answer in
        [Yy] | [Yy][Ee][Ss]) ;;
        *) fail "No files changed. To install them yourself, run: sudo apt install$wanted" ;;
    esac
    # The redirects are for questions from sudo and apt, not for file access.
    # An unrelated broken source must not stop this. The next command decides.
    # shellcheck disable=SC2024
    sudo apt-get update </dev/tty
    # Never let apt remove something else to make room for these.
    # shellcheck disable=SC2024,SC2086
    sudo apt-get install -y --no-remove --no-install-recommends $wanted </dev/tty
    find_missing
    [ -z "$missing" ] ||
        fail "These packages are still missing:$missing. Bluadio is not installed. Read the apt message above, fix it and run the same line again."
    case " $wanted " in
        *' bluez '* | *' pipewire'* | *' wireplumber '* | *' libspa'*)
            fail 'The packages are installed. To start their audio services, sign out, sign in again and run the same line once more.'
            ;;
    esac
}

run() {
    # The script itself arrives on stdin, so questions must be read from the terminal.
    if terminal; then
        "$@" </dev/tty
    else
        "$@" </dev/null
    fi
}

main() {
    action=${1:-install}
    [ $# -eq 0 ] || shift
    case "$action $*" in
        'install ' | 'install --enable-linger') ;;
        'uninstall ' | 'uninstall --keep-data') ;;
        '-h ' | '--help ') usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
    [ "$(uname -s)" = Linux ] || fail 'Run this on the Linux host with the Bluetooth adapter.'
    [ "$(id -u)" -ne 0 ] || fail 'Run as the audio user without sudo. No files changed.'
    [ -n "${HOME:-}" ] || fail 'HOME is not set. No files changed.'

    root=$HOME/.local/share/bluadio
    if [ "$action" = uninstall ]; then
        if [ ! -e "$root/install.json" ]; then
            say 'Bluadio is not installed for this user. No files changed.'
            exit 0
        fi
        if "$root/bluadio" --version >/dev/null 2>&1; then
            run "$root/bluadio" uninstall "$@"
            exit
        fi
    fi

    umask 077
    work=$(mktemp -d) || fail 'Could not create a temporary folder. No files changed. Set TMPDIR to a folder you can write to.'
    trap 'rm -rf "$work"' EXIT
    trap 'exit 130' HUP INT PIPE TERM
    if [ "$action" = install ]; then
        # Checking the signature needs openssl. Otherwise look at the system first,
        # so nobody installs packages for a release that cannot run here.
        command -v openssl >/dev/null 2>&1 || packages
        choose
        packages
    else
        choose
    fi
    download
    "$work/bluadio" --version >/dev/null ||
        fail 'The program does not start on this system. No files changed. Use a 64-bit OS. If the temporary folder forbids programs, set TMPDIR to another folder.'
    run "$work/bluadio" "$action" "$@"
}

# Last on purpose, with braces, so a download cut short anywhere runs nothing.
{ main "$@"; }
