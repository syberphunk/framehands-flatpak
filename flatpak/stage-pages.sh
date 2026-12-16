#!/usr/bin/env bash
set -euo pipefail

repo=${1:?usage: stage-pages.sh <repo-dir> <base-url> <out-dir>}
base=${2:?usage: stage-pages.sh <repo-dir> <base-url> <out-dir>}
out=${3:?usage: stage-pages.sh <repo-dir> <base-url> <out-dir>}

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ID=io.github.syberphunk.FrameHands
BRANCH=stable
REMOTE=framehands
base=${base%/}
pubkey=$here/signing-key.asc

[ -d "$repo/objects" ] || { echo "$repo is not an OSTree repository" >&2; exit 1; }

sign=()
key_line=
if [ -n "${FP_GPG_HOMEDIR:-}" ]; then
  key=$(gpg --with-colons --import-options show-only --import "$pubkey" | awk -F: '/^fpr:/{print $10; exit}')
  [ -n "$key" ] || { echo "no key in $pubkey" >&2; exit 1; }
  sign=(--gpg-sign="$key" --gpg-homedir="$FP_GPG_HOMEDIR")
  key_line="GPGKey=$(gpg --dearmor < "$pubkey" | base64 -w0)"
fi

rm -rf "$out"
mkdir -p "$out"
cp -a "$repo/." "$out/"
flatpak build-update-repo "${sign[@]}" --generate-static-deltas --prune "$out" >/dev/null
touch "$out/.nojekyll"

ref=app/$ID/aarch64/$BRANCH
commit=$(cat "$out/refs/heads/$ref")
[[ $commit =~ ^[0-9a-f]{64}$ ]] || { echo "no commit for $ref in $out" >&2; exit 1; }
cat > "$out/update.json" <<JSON
{
  "ref": "$ref",
  "commit": "$commit",
  "tag": "${RELEASE_TAG:-}",
  "published": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
JSON

cat > "$out/$ID.flatpakref" <<REF
[Flatpak Ref]
Name=$ID
Branch=$BRANCH
Title=FrameHands
Url=$base/
SuggestRemoteName=$REMOTE
RuntimeRepo=https://dl.flathub.org/repo/flathub.flatpakrepo
IsRuntime=false
${key_line}
REF

cat > "$out/$REMOTE.flatpakrepo" <<REPO
[Flatpak Repo]
Title=FrameHands
Url=$base/
${key_line}
REPO

sed -e "s#@URL@#$base#g" -e "s#@TAG@#${RELEASE_TAG:-development build}#g" "$here/index.html" > "$out/index.html"

echo "$base/$ID.flatpakref"
