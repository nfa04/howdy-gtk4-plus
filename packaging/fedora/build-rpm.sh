#!/bin/sh
# Build the howdy-gtk and howdy-service RPMs from the current tree (including uncommitted
# changes and new files) into <repo>/_rpm. Does not install anything.
# Extra rpmbuild arguments (e.g. --nodeps) can be passed through, e.g.:  build-rpm.sh --nodeps
set -eu

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
cd "$root"

name=howdy-gtk
version=$(grep -o "[, ]version: *'[^']*'" meson.build | head -n1 | cut -d"'" -f2)
[ -n "$version" ] || { echo "cannot determine version from meson.build" >&2; exit 1; }

# Results land in $HOWDY_RPM_TOPDIR (default: <repo>/_rpm, gitignored).
topdir=${HOWDY_RPM_TOPDIR:-$root/_rpm}
# rpmbuild's generated scripts do not quote paths: refuse whitespace early.
case "$topdir" in
    *[[:space:]]*) echo "error: '$topdir' contains whitespace, which rpmbuild cannot handle." >&2
                   echo "       Set HOWDY_RPM_TOPDIR to a directory without spaces." >&2
                   exit 1 ;;
esac
mkdir -p "$topdir/SOURCES" "$topdir/SPECS"

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "warning: working tree has uncommitted changes; they are included in the tarball" >&2
fi

# Snapshot the working tree (tracked changes AND untracked, non-ignored files) as a tree
# object through a temporary index, so the real index/working tree are never touched.
idx=$(mktemp)
trap 'rm -f "$idx"' EXIT
cp "$(git rev-parse --git-dir)/index" "$idx"
GIT_INDEX_FILE=$idx git add -A
tree=$(GIT_INDEX_FILE=$idx git write-tree)
git archive --format=tar.gz --prefix="$name-$version/" -o "$topdir/SOURCES/$name-$version.tar.gz" "$tree"
cp "$here/howdy-gtk.spec" "$topdir/SPECS/"

rpmbuild -ba "$topdir/SPECS/howdy-gtk.spec" --define "_topdir $topdir" "$@"

echo
echo "Packages:"
find "$topdir/RPMS" "$topdir/SRPMS" -name '*.rpm' -print
