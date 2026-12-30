#!/bin/sh
# Install or remove Bluadio. This address never changes:
#   curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
#   curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
# It only finds the newest release and runs the installer published with it. That
# installer (source: tools/install.sh) checks the program before running it.
SITE=https://github.com/eigger/bluadio/releases
LIST='https://api.github.com/repos/eigger/bluadio/releases?per_page=30'
LOCAL='To remove an installed copy, run ~/.local/bin/bluadio uninstall.'

fail() {
    printf 'Bluadio: %s\n' "$*" >&2
    exit 1
}

fetch() { # address, file: prints the HTTP status
    curl -sSL --proto '=https' --proto-redir '=https' --connect-timeout 10 \
        --max-time 60 --max-filesize 4194304 -w '%{http_code}' -o "$work/$2" "$1" ||
        printf ' curl %s' $?
}

unreachable() { # status from fetch
    case $1 in
        *' curl 23') fail "Could not save the download. No files changed. Free some space in ${work%/*} or set TMPDIR to another folder." ;;
        403 | 429) fail "GitHub is limiting requests from this network. No files changed. Try again in an hour or use the address of a release on $SITE. $LOCAL" ;;
        *) fail "Could not reach GitHub ($1). No files changed. Check the connection and run the same line again. $LOCAL" ;;
    esac
}

newest_beta() { # prints the address of its installer
    tr ',' '\n' <"$work/releases" |
        sed -n 's|.*"browser_download_url": *"\('"$SITE"'/download/v[0-9][0-9.]*b[0-9][0-9]*/install\.sh\)".*|\1|p' |
        head -n 1
}

main() {
    command -v curl >/dev/null 2>&1 || fail 'curl is missing. No files changed. On Debian run: sudo apt install curl'
    umask 077
    work=$(mktemp -d) || fail 'Could not create a temporary folder. No files changed. Set TMPDIR to a folder you can write to.'
    trap 'rm -rf "$work"' EXIT
    trap 'exit 130' HUP INT PIPE TERM

    # GitHub resolves this address to the newest stable release and ignores betas.
    status=$(fetch "$SITE/latest/download/install.sh" install.sh)
    if [ "$status" = 404 ]; then
        status=$(fetch "$LIST" releases)
        [ "$status" = 200 ] || unreachable "$status"
        # Never fall back to an unsigned beta because a stable release is incomplete.
        if tr ',' '\n' <"$work/releases" | grep -q '"prerelease": *false'; then
            fail "The newest stable release has no installer yet. No files changed. Try again later or choose a release on $SITE. $LOCAL"
        fi
        beta=$(newest_beta)
        [ -n "$beta" ] || fail 'There is no public release yet. No files changed.'
        status=$(fetch "$beta" install.sh)
    fi
    [ "$status" = 200 ] || unreachable "$status"
    [ -s "$work/install.sh" ] || unreachable 'empty reply'

    # The installer reads its questions from the terminal, not from this pipe.
    sh "$work/install.sh" "$@" </dev/null
}

# Last on purpose, with braces, so a download cut short anywhere runs nothing.
{ main "$@"; }
