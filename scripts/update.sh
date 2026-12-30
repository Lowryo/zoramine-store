#!/usr/bin/env bash
# Moves the app to the newest stable Zakura 1.x release. Changes nothing if already current.
set -euo pipefail
cd "$(dirname "$0")/.."
app=zoramine-zcash; compose=$app/docker-compose.yml; manifest=$app/umbrel-app.yml

# First run on GitHub: point the icon at this repository.
if [ -n "${GITHUB_REPOSITORY:-}" ] && ! grep -q '^icon:' $manifest; then
  echo "icon: https://raw.githubusercontent.com/$GITHUB_REPOSITORY/${GITHUB_REF_NAME:-main}/$app/icon.svg" >> $manifest
fi

new=$(git ls-remote --tags https://github.com/zakura-core/zakura 'v1.*' |
  sed -nE 's#.*refs/tags/v(1\.[0-9]+\.[0-9]+)$#\1#p' | sort -V | tail -1)
# Compare the node version; the app version can carry a fourth number for packaging fixes.
old=$(sed -nE 's/^ *NODE_VERSION: "(.*)"/\1/p' $compose)
[ -n "$new" ] || { echo "No release found" >&2; exit 1; }
[ "$new" != "$old" ] || { echo "Already on $old"; exit 0; }
[ "$(printf '%s\n' "$old" "$new" | sort -V | tail -1)" = "$new" ] || { echo "Refusing to downgrade" >&2; exit 1; }

# The image must exist, support the Pi, and is pinned by digest.
accept='Accept: application/vnd.oci.image.index.v1+json'
token=$(curl -fsS 'https://auth.docker.io/token?service=registry.docker.io&scope=repository:zakuracore/zakura:pull' | jq -r .token)
url=https://registry-1.docker.io/v2/zakuracore/zakura/manifests/$new
curl -fsS -H "Authorization: Bearer $token" -H "$accept" "$url" |
  jq -e 'any(.manifests[]; .platform.architecture=="arm64")' >/dev/null
digest=$(curl -fsSI -H "Authorization: Bearer $token" -H "$accept" "$url" |
  tr -d '\r' | sed -nE 's/^docker-content-digest: (sha256:[0-9a-f]{64})$/\1/Ip')
[ -n "$digest" ] || { echo "No digest" >&2; exit 1; }

# The block after which this release shuts itself down. 0 hides it in the dashboard.
src=$(curl -fsS "https://raw.githubusercontent.com/zakura-core/zakura/v$new/crates/zakurad/src/components/sync/end_of_support.rs" || true)
val() { sed -nE "s/^(pub )?const $1: [A-Za-z0-9]+ = (Height\()?([0-9_]+).*/\3/p" <<<"$src" | tr -d _; }
cap=$(val MAINNET_EOS_HEIGHT); rel=$(val ESTIMATED_RELEASE_HEIGHT); days=$(val EOS_PANIC_AFTER); last=0
if [ -n "$rel" ] && [ -n "$days" ]; then last=$((rel + days * 3456)); fi
if [ -n "$cap" ] && { [ "$last" = 0 ] || [ "$cap" -lt "$last" ]; }; then last=$cap; fi

sed -i -E "s#(zakuracore/zakura:)[^ ]+#\1$new@$digest#; s/(NODE_VERSION: )\"[^\"]*\"/\1\"$new\"/; s/(NODE_LAST_BLOCK: )\"[^\"]*\"/\1\"$last\"/" $compose
sed -i -E "s/^version: .*/version: \"$new\"/" $manifest
echo "Updated $old to $new (last block $last)"
