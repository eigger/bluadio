#!/bin/sh
# Repository owner only. Creates the release signing key once and stores it where
# only an approved run on main can use it. Needs openssl and a signed-in gh.
#   sh tools/new-key.sh
# Run it again to repair the GitHub side. An existing key is never replaced.
set -eu
umask 077
repo=eigger/bluadio
folder=${XDG_CONFIG_HOME:-$HOME/.config}/bluadio-release
key=$folder/signing.key
trust=$(dirname "$0")/trust.json

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

for tool in openssl gh; do
    command -v "$tool" >/dev/null 2>&1 || fail "Install $tool and run this again. Nothing changed."
done
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 130' HUP INT TERM
user=$(gh api user --jq .id) || fail 'Sign in with: gh auth login. Nothing changed.'

if [ ! -e "$key" ]; then
    # Installed programs trust the published key. A second one would lock them out.
    [ ! -e "$trust" ] || fail "$trust exists but $key does not. Restore the key from your backup."
    if gh api "repos/$repo/environments" --jq '.environments[].name' >"$work/names" &&
        { ! grep -qx release "$work/names" || gh secret list --repo "$repo" --env release \
            --json name --jq '.[].name' >"$work/secrets"; }; then
        if grep -qsx RELEASE_KEY "$work/secrets"; then
            fail "GitHub already holds a signing key. Restore $key from your backup. Nothing changed."
        fi
    else
        fail 'Could not check GitHub for an existing key. Nothing changed. Run this again.'
    fi
    mkdir -p "$folder"
    openssl ecparam -name prime256v1 -genkey -noout -out "$key.new"
    mv "$key.new" "$key"
fi
public=$(openssl ec -in "$key" -pubout 2>/dev/null) || fail "Could not read $key"
line=$(printf '%s\n' "$public" | awk '{ printf "%s\\n", $0 }')
made=$(printf '{\n  "feed": "https://github.com/%s/releases/latest/download/",\n  "keys": ["%s"]\n}' "$repo" "$line")
if [ -e "$trust" ]; then
    grep -qF -e "$line" "$trust" || fail "$trust does not contain the public half of $key. Restore the matching key."
fi

# The secret can be read only by jobs on main that the owner has approved.
gh api -X PUT "repos/$repo/environments/release" --input - >/dev/null <<J
{"reviewers": [{"type": "User", "id": $user}],
 "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
J
branches=repos/$repo/environments/release/deployment-branch-policies
allowed=$(gh api "$branches" --jq '.branch_policies[].name')
case $allowed in
    '') gh api -X POST "$branches" -f name=main >/dev/null ;;
    main) ;;
    *) fail "The release environment allows other branches: $allowed. Remove them in the repository settings and run this again." ;;
esac
gh secret set RELEASE_KEY --repo "$repo" --env release <"$key"
if [ ! -e "$trust" ]; then
    printf '%s\n' "$made" >"$trust.new"
    chmod 644 "$trust.new"
    mv "$trust.new" "$trust"
fi

printf '\nDone. The public key is in %s. Commit that file.\n' "$trust"
printf 'Back up %s offline now, for example in a password manager.\n' "$key"
printf 'Without it, installed copies cannot accept another update. Never share or commit it.\n'
