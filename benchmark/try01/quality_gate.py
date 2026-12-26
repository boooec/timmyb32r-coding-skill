"""Fail closed at benchmark entry points, before any provider or candidate work."""

import sys


def add_option(parser, *, mode=None):
    """Pin the default to the supported gate, or require strict on legacy runners."""
    parser.allow_abbrev = False
    parser.add_argument("--quality-gate", choices=("strict", "diagnostic", "off"),
                        action="append", help=f"Quality Gate mode (default: {mode or 'strict'})")


def start(args, *, mode=None):
    if args.quality_gate and len(args.quality_gate) != 1:
        raise SystemExit("Quality Gate: specify one mode")
    requested = args.quality_gate[0] if args.quality_gate else mode or "strict"
    args.quality_gate = requested
    if mode is None and requested == "off":
        print("Quality Gate: off (explicit opt-out)", file=sys.stderr, flush=True)
        return requested
    if mode is None or requested != mode:
        supported = mode or "off (explicit opt-out only)"
        raise SystemExit(f"Quality Gate: {requested} unavailable for this protocol. Supported: {supported}")
    print(f"Quality Gate: {mode}", file=sys.stderr, flush=True)
    return mode
