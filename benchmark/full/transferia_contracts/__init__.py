"""Published calls, reference adapters and independent Go tests for Transferia."""

from importlib import import_module
import re


def contract(task_id, number, module):
    if not re.fullmatch(r"[PEL][0-9]{2}", task_id):
        raise ValueError(f"Unknown Transferia project {task_id}")
    provider = import_module("." + task_id.lower(), __name__)
    description, adapter, tests = provider.contract(number)
    if not description.strip() or not tests.strip():
        raise ValueError(f"Missing behavioral contract for {task_id} / {number}")
    return tuple(value.replace("$MODULE", module) for value in (description, adapter, tests))
