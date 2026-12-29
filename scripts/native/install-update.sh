#!/bin/sh
# Installed resource, never downloaded script text. The application has already
# authenticated the release. Recheck the actual file after the old process exits.
set -eu
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH
umask 077
parent=$1
file=$2
expected=$3
case "$parent" in ''|*[!0-9]*|0) exit 1;; esac
case "$file" in /*) ;; *) exit 1;; esac
limit=60
while kill -0 "$parent" 2>/dev/null; do
    [ "$limit" -gt 0 ] || exit 1
    limit=$((limit - 1))
    sleep 1
done
[ -f "$file" ] && [ ! -L "$file" ] || exit 1
resources=$(cd "$(dirname "$0")" && pwd -P)
case "$(uname -s)" in
    Linux)
        actual=$(sha256sum < "$file")
        [ "${actual%% *}" = "$expected" ] || exit 1
        [ "$resources" = '/opt/devtonic-suite' ] || exit 1
        [ "$(dpkg-deb -f "$file" Package)" = 'devtonic-suite' ] || exit 1
        [ "$(dpkg-deb -f "$file" Architecture)" = amd64 ] || exit 1
        old=$(dpkg-query -W -f='${Version}' devtonic-suite)
        version=$(dpkg-deb -f "$file" Version)
        dpkg --compare-versions "$version" gt "$old" || exit 1
        # Only an explicit restart appends the signed target version.
        if [ -n "${6:-}" ]; then
            [ "$(id -u)" -gt 0 ] || exit 1
            [ "$(printf '%s' "$6" | sed 's/a/~a/')" = "$version" ] || exit 1
        fi
        # The system prompts for authorization. Only the signed envelope and bytes
        # cross into the fixed, root-owned verifier, never a user-writable path.
        { printf '%s\n' "$5"; cat "$file"; } | /usr/bin/pkexec --disable-internal-agent "$resources/install-deb"
        if [ -n "${6:-}" ]; then
            # Back in the original user's shell, never inside pkexec. Check
            # the actual result, then drop the bundle flock before startup.
            [ "$(dpkg-query -W -f='${Status} ${Version}' devtonic-suite)" = "install ok installed $version" ] || exit 1
            exec </dev/null
            exec /usr/bin/devtonic-suite
        fi
        ;;
    Darwin)
        current=${4:?missing current version}
        case "$resources" in */Applications/'Devtonic Suite.app/Contents/Resources') ;; *) exit 1;; esac
        app=${resources%/Contents/Resources}
        helper=$resources/install-update-mac
        [ -w "${app%/*}" ] && [ -f "$helper" ] && [ -x "$helper" ] && [ ! -L "$helper" ] || exit 1
        info() { /usr/libexec/PlistBuddy -c "Print :$2" "$1/Contents/Info.plist"; }
        bundle() {
            for path in "$1" "$1/Contents" "$1/Contents/Info.plist" "$1/Contents/MacOS" "$1/Contents/MacOS/devtonic-suite"; do
                [ ! -L "$path" ] || return 1
            done
            [ -f "$1/Contents/Info.plist" ] && [ -f "$1/Contents/MacOS/devtonic-suite" ] &&
                [ -x "$1/Contents/MacOS/devtonic-suite" ] && [ "$(info "$1" CFBundlePackageType)" = APPL ] &&
                [ "$(info "$1" CFBundleIdentifier)" = 'com.devtonic0.suite' ] &&
                [ "$(info "$1" CFBundleExecutable)" = devtonic-suite ]
        }
        # The short version omits Suite's prerelease suffix.
        installed() { bundle "$app" && [ "$(info "$app" CFBundleVersion)" = "$current" ]; }
        installed || exit 1
        exec 3< "$app/Contents/Info.plist"
        stage=$(mktemp -d "${app%/*}/.devtonic-upgrade.XXXXXXXX")
        cd "$stage"
        mount=$stage/volume
        snapshot=./update.dmg
        cleanup() {
            [ . -ef "$stage" ] || return 1
            if [ -d "$mount" ]; then rmdir "$mount" 2>/dev/null || hdiutil detach "$mount" -quiet || return; fi
            rm -rf ./new.app
            rm -f "$snapshot"
            cd .. && rmdir "$stage"
        }
        trap cleanup EXIT
        trap 'exit 1' INT TERM HUP
        chmod 700 .
        cp "$file" "$snapshot"
        [ -f "$snapshot" ] && [ ! -L "$snapshot" ] || exit 1
        chmod 400 "$snapshot"
        actual=$(/usr/bin/shasum -a 256 < "$snapshot")
        [ "${actual%% *}" = "$expected" ] || exit 1
        mkdir ./volume
        [ . -ef "$stage" ] || exit 1
        hdiutil attach -readonly -nobrowse -quiet -mountpoint "$mount" "$snapshot"
        src="./volume/Devtonic Suite.app"
        bundle "$src" || exit 1
        ditto "$src" ./new.app
        [ . -ef "$stage" ] || exit 1
        hdiutil detach "$mount" -quiet
        bundle ./new.app && installed || exit 1
        if [ -n "${5:-}" ]; then
            [ "$(info ./new.app CFBundleVersion)" = "$5" ] || exit 1
        fi
        # Keep this shell alive to clean up the exchanged bundle on success.
        "$helper" "$app" ./new.app <&3
        if [ -n "${5:-}" ]; then
            bundle "$app" && [ "$(info "$app" CFBundleVersion)" = "$5" ] || exit 1
            trap - EXIT
            cleanup
            exec 3<&- </dev/null
            exec "$app/Contents/MacOS/devtonic-suite"
        fi
        ;;
    *) exit 1;;
esac
