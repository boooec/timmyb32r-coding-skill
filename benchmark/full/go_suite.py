"""Identify tests disabled by the publisher before any executable assertion."""

import re


def disabled_tests(source: str) -> set[str]:
    """Only unconditional, first-statement skips in the trusted upstream suite are inactive."""
    pattern = (r"(?m)^func (Test\w+)\(t \*testing.T\) \{\n"
               r"(?:[ \t]*//[^\n]*\n)*[ \t]*t\.Skip\(")
    return set(re.findall(pattern, source))
