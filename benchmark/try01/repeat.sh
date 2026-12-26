#!/bin/sh
# Usage: TRY01_MAX_USED=80 sh benchmark/try01/repeat.sh --quality-gate off
# The Codex client requires the weekly ceiling; TIMMY_CLIENT=dsh never
# reads it. Stage-by-stage runs without the variable are the manual mode.
set -eu
if [ "${1:-}" != "--quality-gate" ] || [ "${2:-}" != "off" ] || [ "$#" -gt 3 ]; then
    echo "Quality Gate: strict unavailable for Try 01. Use --quality-gate off [directory] for the frozen protocol." >&2
    exit 2
fi
shift 2
echo "Quality Gate: off (explicit opt-out)" >&2
umask 077
if [ "${TIMMY_CLIENT:-codex}" = codex ]; then
    : "${TRY01_MAX_USED:?Set the maximum weekly usage percentage before running}"
    case "$TRY01_MAX_USED" in
        *[!0-9]*|0) echo "Expected a percentage 1-100" >&2; exit 2 ;;
    esac
    test "$TRY01_MAX_USED" -le 100 || exit 2
fi
if [ "$#" -gt 0 ]; then
    experiment=$(cd "$1" && pwd -P)
else
    experiment=$(mktemp -d)
fi
cd "$(dirname "$0")"
echo "Private run directory: $experiment"
python3 -IB run.py --quality-gate off "$experiment" prepare
python3 -IB run.py --quality-gate off "$experiment" preflight
for stage in pilot first handoff grade review pairs reverse report; do
    echo "Stage $stage"
    python3 -IB run.py --quality-gate off "$experiment" "$stage"
done
echo "Local report: $experiment/report"
