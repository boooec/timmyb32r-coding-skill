"""Live benchmark for the complete development workflows."""

from pathlib import Path
import sys


# The inherited suites import their siblings by name. Use the same search
# order for the entry point, isolated pilot checks and the test suite.
_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT / directory) for directory in (
    "benchmark/diagnostic", "bench/transferia", "benchmark/try01", "integrations/codex",
)]
