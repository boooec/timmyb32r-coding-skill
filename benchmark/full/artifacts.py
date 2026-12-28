"""Private files of one run. Evidence is immutable, summaries can be rebuilt."""

import hashlib
import json
import os
from pathlib import Path
import tempfile


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_text(path: Path, text: str):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    try:
        with stream:
            stream.write(text)
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


def write_json(path: Path, value):
    write_text(path, canonical(value) + "\n")
