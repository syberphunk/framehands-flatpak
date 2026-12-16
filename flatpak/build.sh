#!/usr/bin/env bash
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/.." && pwd)
ID=io.github.syberphunk.FrameHands
RUNTIME=org.gnome.Platform
RUNTIME_BRANCH=51
BRANCH=stable
FLATHUB=https://dl.flathub.org/repo/flathub.flatpakrepo

usage() { echo "usage: flatpak/build.sh --payload framehands-aarch64.tar.gz --version VERSION [--out DIR] [--bundle [--repo-url URL]]" >&2; exit 2; }
payload= version= out=$root/build/flatpak bundle=0 repo_url=
while [ $# -gt 0 ]; do
  case $1 in
    --payload) payload=${2:-}; shift ;;
    --version) version=${2:-}; shift ;;
    --out) out=${2:-}; shift ;;
    --bundle) bundle=1 ;;
    --repo-url) repo_url=${2:-}; shift ;;
    *) usage ;;
  esac
  shift
done
[ -f "$payload" ] && [ -n "$version" ] && [ -n "$out" ] || usage
case $version in *[!0-9A-Za-z.+-]*) echo "unsupported version: $version" >&2; exit 1 ;; esac
command -v flatpak >/dev/null || { echo "flatpak is not installed" >&2; exit 1; }
flatpak info --arch=aarch64 "$RUNTIME//$RUNTIME_BRANCH" >/dev/null 2>&1 ||
  { echo "needs $RUNTIME//$RUNTIME_BRANCH for aarch64 from Flathub" >&2; exit 1; }

if tar -tzf "$payload" | grep -E '(^/|(^|/)\.\.(/|$))' >/dev/null; then
  echo "payload has unsafe paths" >&2; exit 1
fi
if tar -tvzf "$payload" | grep -E '^[lh]' >/dev/null; then
  echo "payload contains links" >&2; exit 1
fi

mkdir -p "$out"
out=$(cd "$out" && pwd)
app=$out/app repo=$out/repo
rm -rf "$app"
flatpak build-init --arch=aarch64 "$app" "$ID" "$RUNTIME" "$RUNTIME" "$RUNTIME_BRANCH"

files=$app/files
lib=$files/lib/framehands
mkdir -p "$lib" "$files/lib/framehands-flatpak" "$files/bin"
tar -xzf "$payload" -C "$lib" --no-same-owner
chmod 755 "$lib/framehands"
rm -f "$lib/install.sh" "$lib/uninstall.sh"
install -m755 "$here/updater.py" "$lib/scripts/framehands-updater.py"
printf 'v%s\n' "$version" > "$lib/.framehands-release-tag"
python3 - "$lib/dashboard/framehands.vrmanifest" <<'PY'
import json, sys
manifest = {"source": "builtin", "applications": [{
    "app_key": "framehands.dashboard", "launch_type": "binary",
    "binary_path_linux_arm": "build/framehands-dashboard",
    "binary_path_linux": "build/framehands-dashboard",
    "is_dashboard_overlay": True,
    "strings": {"en_us": {"name": "FrameHands", "description": "Hand tracking controls"}}}]}
with open(sys.argv[1], "w") as stream:
    stream.write(json.dumps(manifest, indent=2) + "\n")
PY
for required in framehands services/framehands-camd.service hands/build/libframehands-camera.so \
    hands/build/fh-camera-receiver hands/build/fh-hands pointer/driver/fh_pointer/driver.vrdrivermanifest \
    pointer/driver/fh_pointer/bin/linuxarm64/driver_fh_pointer.so dashboard/build/framehands-dashboard \
    scripts/camera-hook.py config/default.conf; do
  [ -e "$lib/$required" ] || { echo "payload is missing $required" >&2; exit 1; }
done

install -m755 "$here/host.py" "$files/lib/framehands-flatpak/host.py"
install -m644 "$here/settings.py" "$files/lib/framehands-flatpak/settings.py"
printf '#!/bin/sh\nexec python3 /app/lib/framehands-flatpak/settings.py "$@"\n' > "$files/bin/framehands-settings"
chmod 755 "$files/bin/framehands-settings"
install -Dm644 "$here/$ID.desktop" "$files/share/applications/$ID.desktop"
printf '#!/bin/sh\nexec python3 /app/lib/framehands-flatpak/settings.py --dashboard\n' > "$files/bin/framehands-dashboard"
chmod 755 "$files/bin/framehands-dashboard"
install -Dm644 "$here/$ID.svg" "$files/share/icons/hicolor/scalable/apps/$ID.svg"
install -d "$files/share/metainfo"
date=$(git -C "$root" log -1 --format=%cs 2>/dev/null || date -u +%F)
sed -e "s|@VERSION@|$version|g" -e "s|@DATE@|$date|g" "$here/$ID.metainfo.xml" > "$files/share/metainfo/$ID.metainfo.xml"

flatpak build-finish "$app" --command=framehands-settings \
  --share=ipc --socket=wayland --socket=fallback-x11 --device=dri \
  --talk-name=org.freedesktop.Flatpak

sign=()
if [ -n "${FP_GPG_HOMEDIR:-}" ]; then
  key=$(gpg --with-colons --import-options show-only --import "$here/signing-key.asc" | awk -F: '/^fpr:/{print $10; exit}')
  [ -n "$key" ] || { echo "no key in flatpak/signing-key.asc" >&2; exit 1; }
  sign=(--gpg-sign="$key" --gpg-homedir="$FP_GPG_HOMEDIR")
fi
commit=$(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)
stamp=$(git -C "$root" log -1 --format=%cI 2>/dev/null || date -u +%FT%TZ)
flatpak build-export --disable-sandbox --arch=aarch64 --timestamp="$stamp" "${sign[@]}" \
  --subject="FrameHands $version ($commit)" "$repo" "$app" "$BRANCH"
flatpak build-update-repo "${sign[@]}" "$repo" >/dev/null
if [ "$bundle" = 1 ]; then
  origin=()
  [ -z "$repo_url" ] || origin=(--repo-url="$repo_url" --gpg-keys="$here/signing-key.asc")
  flatpak build-bundle --arch=aarch64 --runtime-repo="$FLATHUB" "${origin[@]}" "$repo" "$out/FrameHands.flatpak" "$ID" "$BRANCH"
fi
echo "$repo"
