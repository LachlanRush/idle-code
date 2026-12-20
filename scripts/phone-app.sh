#!/usr/bin/env bash
# A project's phone app (SPEC.md §10, "Phone app" in its settings on the page): a standalone Android app that is a
# full-screen window onto the project's site, made and signed with ~/Projects/secure-webapp. Run by idle-code on this
# PC, never in a container: it creates and uses the app's signing key (~/.config/secure-webapp/keys/).
#
#   phone-app.sh --name <name> --url <https address> [--icon <svg|png>] [--version <code> <name>]
#                --apk-dir <folder> [--source-dir <folder>]
#
# It never runs the project's own code: the project's builds can change its android/ folder, and this runs with every
# signing key on this PC in reach. So each time it makes the app afresh from the template in a scratch folder
# (new-app.sh), sets the version (a rebuild: the project's android/app.properties, raised by idle-code), builds it
# there with the template's build.sh, and copies the signed APK into --apk-dir (idle-code's, which serves it).
# --source-dir (the first time only): the app's source as made, before building, without keystore.properties or
# local.properties, for idle-code to put in the project as android/ and commit. Nothing it leaves names a key.
set -euo pipefail

template=${SECURE_WEBAPP:-$HOME/Projects/secure-webapp}
name="" url="" icon="" vcode="" vname="" apks="" source=""
while [ $# -gt 0 ]; do
  case $1 in
    --name) name=$2; shift 2 ;;
    --url) url=$2; shift 2 ;;
    --icon) icon=$2; shift 2 ;;
    --version) vcode=$2; vname=$3; shift 3 ;;
    --apk-dir) apks=$2; shift 2 ;;
    --source-dir) source=$2; shift 2 ;;
    *) echo "phone-app.sh: unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$name" ] && [ -n "$apks" ] || { echo "phone-app.sh: --name and --apk-dir are needed" >&2; exit 2; }
[[ $url =~ ^https://[^[:space:]]+$ ]] || { echo "The address must start with https:// ($url)" >&2; exit 2; }
if [ -n "$vcode" ]; then
  [[ $vcode =~ ^[0-9]+$ && $vname =~ ^[0-9]+(\.[0-9]+)*$ ]] || { echo "Not a version: $vcode $vname" >&2; exit 2; }
fi
[ -x "$template/new-app.sh" ] || { echo "No template at $template (new-app.sh missing)" >&2; exit 1; }

work=$(mktemp -d "${TMPDIR:-/tmp}/phone-app.XXXXXX")
trap 'rm -rf "$work"' EXIT
args=(--name "$name" --url "$url" --out "$work/android")
if [ -n "$icon" ]; then
  [ -f "$icon" ] && [ ! -L "$icon" ] || { echo "The icon isn't a plain file: $icon" >&2; exit 1; }
  ext=${icon##*.}
  ext=${ext,,}
  case $ext in svg|png) ;; *) echo "The icon must be an svg or a png: $icon" >&2; exit 1 ;; esac
  cp -- "$icon" "$work/icon.$ext"            # a copy: what's built is what was checked
  args+=(--icon "$work/icon.$ext")
fi

echo "== new-app.sh ${args[*]}"
"$template/new-app.sh" "${args[@]}"
app=$work/android
[ -f "$app/app.properties" ] && [ -x "$app/build.sh" ] || { echo "new-app.sh made no app.properties or build.sh" >&2; exit 1; }

if [ -n "$vcode" ]; then                     # versionCode and versionName, whatever the keys' case or separators
  awk -v c="$vcode" -v n="$vname" '
    { k = $0; sub(/[=:].*/, "", k); k = tolower(k); gsub(/[^a-z0-9]/, "", k) }
    k == "versioncode" && /[=:]/ { sub(/[ \t]*[=:].*/, "=" c); found++ }
    k == "versionname" && /[=:]/ { sub(/[ \t]*[=:].*/, "=" n); found++ }
    { print }
    END { exit found == 2 ? 0 : 1 }' "$app/app.properties" > "$work/app.properties" ||
    { echo "app.properties has no versionCode and versionName to set" >&2; exit 1; }
  mv "$work/app.properties" "$app/app.properties"
  echo "== version $vcode ($vname)"
fi

if [ -n "$source" ]; then
  rm -rf "$work/source"
  cp -a "$app" "$work/source"
  rm -f "$work/source/keystore.properties" "$work/source/local.properties"
fi

echo "== build.sh"
(cd "$app" && ./build.sh)
apk=$(ls -t "$app"/dist/*.apk 2>/dev/null | head -n 1 || true)
[ -n "$apk" ] || { echo "build.sh made no APK in dist/" >&2; exit 1; }

mkdir -p "$apks"
cp -- "$apk" "$apks/"
if [ -n "$source" ]; then
  rm -rf "$source"
  mkdir -p "$(dirname "$source")"
  cp -a "$work/source" "$source"
fi
echo "== apk $(basename "$apk")"
