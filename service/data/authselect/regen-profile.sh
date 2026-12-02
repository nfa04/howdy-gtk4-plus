#!/bin/sh
# (Re)generate the authselect custom profile "howdy" from a default profile.
# Usage: regen-profile.sh [--base NAME] [--root DIR] [--gate PATH]
#   --gate PATH installed howdy-gate (default /usr/libexec/howdy-gate)
#   --root DIR  test mode: no authselect calls, work inside DIR (templates are
#               copied from the system default profile into DIR/etc/authselect/custom/howdy)
set -eu

BASE=local
ROOT=
GATE=/usr/libexec/howdy-gate
while [ $# -gt 0 ]; do
    case "$1" in
        --base) BASE=${2:?}; shift 2 ;;
        --root) ROOT=${2:?}; shift 2 ;;
        --gate) GATE=${2:?}; shift 2 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
case "$GATE" in
    /*[!A-Za-z0-9_./-]*|"") echo "invalid gate path: $GATE" >&2; exit 2 ;;
    /*) ;;
    *) echo "invalid gate path: $GATE" >&2; exit 2 ;;
esac
case "$BASE" in
    *[!A-Za-z0-9_-]*|"") echo "invalid base: $BASE" >&2; exit 2 ;;
esac

BASE_DIR=${HOWDY_AUTHSELECT_BASE_DIR:-/usr/share/authselect/default}/$BASE
PROFILE_DIR=$ROOT/etc/authselect/custom/howdy
GATE_LINE="auth        [success=ignore default=1]                   pam_exec.so quiet $GATE {include if \"with-howdy\" and not \"with-pam-u2f-2fa\"}"
LINE='auth        sufficient                                   pam_howdy.so {include if "with-howdy" and not "with-pam-u2f-2fa"}'

[ -d "$BASE_DIR" ] || { echo "base profile not found: $BASE_DIR" >&2; exit 1; }

if [ -f "$PROFILE_DIR/.howdy-base" ] && [ "$(cat "$PROFILE_DIR/.howdy-base")" != "$BASE" ]; then
    if [ -n "$ROOT" ]; then rm -rf "$PROFILE_DIR"; else authselect create-profile howdy -b "$BASE" --symlink-meta --symlink-nsswitch --symlink-dconf >/dev/null 2>&1 || rm -rf "$PROFILE_DIR"; fi
fi

if [ ! -d "$PROFILE_DIR" ]; then
    if [ -n "$ROOT" ]; then
        mkdir -p "$PROFILE_DIR"
        cp -a "$BASE_DIR"/. "$PROFILE_DIR"/
    else
        authselect create-profile howdy -b "$BASE" --symlink-meta --symlink-nsswitch --symlink-dconf >/dev/null
    fi
fi

for f in system-auth password-auth README; do
    [ -f "$BASE_DIR/$f" ] || continue
    rm -f "$PROFILE_DIR/$f"
    cp "$BASE_DIR/$f" "$PROFILE_DIR/$f"
done

for f in system-auth password-auth; do
    [ -f "$PROFILE_DIR/$f" ] || continue
    tmp=$PROFILE_DIR/$f.tmp.$$
    awk -v gate="$GATE_LINE" -v line="$LINE" '
        { print }
        /pam_faillock\.so preauth/ && !done { print gate; print line; done = 1 }
        END { if (!done) exit 3 }
    ' "$PROFILE_DIR/$f" > "$tmp" || { rm -f "$tmp"; echo "no pam_faillock preauth line in $f" >&2; exit 1; }
    cat "$tmp" > "$PROFILE_DIR/$f"
    rm -f "$tmp"
done

if [ -f "$PROFILE_DIR/README" ]; then
    cat >> "$PROFILE_DIR/README" <<'README'

with-howdy::
    Enable authentication with face recognition through *pam_howdy*.
    Ignored when with-pam-u2f-2fa is enabled.
README
fi

printf '%s\n' "$BASE" > "$PROFILE_DIR/.howdy-base"
