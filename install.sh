#!/bin/sh
set -eu

usage() { echo "usage: install.sh [--uninstall]" >&2; exit 2; }

uninstall=0
if [ $# -gt 1 ]; then usage; fi
if [ $# -eq 1 ]; then
    [ "$1" = "--uninstall" ] || usage
    uninstall=1
fi

repo=$(cd "$(dirname "$0")" && pwd -P)
dir="$HOME/.local/bin"
names="cmux-work work-status"

if [ "$uninstall" -eq 1 ]; then
    # The wrapper ./setup writes when python3 is too old: a regular file
    # whose second line is exactly this marker.
    marker="# cmux-work launcher (made by setup)"
    for n in $names; do
        link="$dir/$n"
        if [ -L "$link" ] && [ "$(readlink "$link")" = "$repo/bin/$n" ]; then
            rm "$link"
        elif [ -f "$link" ] && [ ! -L "$link" ] && [ "$(sed -n 2p "$link")" = "$marker" ]; then
            rm "$link"
        fi
    done
    exit 0
fi

mkdir -p "$dir"
for n in $names; do
    link="$dir/$n"
    if [ -e "$link" ] && [ ! -L "$link" ]; then
        echo "install.sh: $link exists and is not a symlink; not touching it" >&2
        exit 1
    fi
done
for n in $names; do
    link="$dir/$n"
    target="$repo/bin/$n"
    if [ -L "$link" ]; then
        old=$(readlink "$link")
        [ "$old" = "$target" ] && continue
        rm "$link"
        echo "Replaced $link (was -> $old)"
    fi
    ln -s "$target" "$link"
done
echo "Installed cmux-work and work-status into $dir"
