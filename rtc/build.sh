#!/bin/sh
# Build the Linux gateway and Android ARM64 helper. Never deploy or contact ADB.
set -eu

usage() { printf 'Usage: %s [amd64|arm64]\n' "$0" >&2; exit 2; }

[ "$#" -le 1 ] || usage
if [ "$#" -eq 0 ]; then
    case "$(uname -m)" in
        x86_64|amd64) arch=amd64 ;;
        aarch64|arm64) arch=arm64 ;;
        *) usage ;;
    esac
else
    arch=$1
fi
case "$arch" in amd64|arm64) ;; *) usage ;; esac

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
go_bin=${GO_BIN:-go}
cd "$root/rtc"
if ! "$go_bin" env GOROOT >/dev/null 2>&1; then
    printf 'Install the Go toolchain (1.25+) or set GO_BIN to its absolute path.\n' >&2
    exit 1
fi

umask 022
out=$root/build/rtc
mkdir -p "$out"
stage=$(mktemp -d "$out/.build-XXXXXX")
cleanup() {
    rm -f -- "$stage/sg-bridge" "$stage/sg-android"
    rmdir -- "$stage"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

"$go_bin" mod verify
CGO_ENABLED=0 GOOS=linux GOARCH=$arch "$go_bin" build -mod=readonly -trimpath -o "$stage/sg-bridge" .
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 "$go_bin" build -mod=readonly -trimpath -ldflags='-s -w' -o "$stage/sg-android" .
chmod 0755 "$stage/sg-bridge" "$stage/sg-android"
mv -f "$stage/sg-bridge" "$out/sg-bridge"
mv -f "$stage/sg-android" "$out/sg-android"
printf 'Built Linux/%s sg-bridge and Android ARM64 sg-android in %s\n' "$arch" "$out"
