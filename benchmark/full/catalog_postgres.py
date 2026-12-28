"""Stage trusted PostgreSQL utilities alongside a disposable test project."""

import io
from pathlib import Path
import re
import tarfile
import tempfile
import uuid

from benchmark.full import catalog_checks as checks


def _stage(archive, folder, files, mode):
    for path, data in sorted(files.items()):
        relative = Path(path)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError(f"Invalid staged path: {path}")
        member = tarfile.TarInfo(f"{folder}/{relative.as_posix()}")
        member.mode = mode
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))


def run(image, files, command, *, env, database, tools, timeout):
    """Keep evaluator tools outside the project and share only the private database network."""
    if not re.fullmatch(r"timmy-full-db-[a-f0-9]{32}", database):
        raise ValueError("Unexpected PostgreSQL container")
    name = f"timmy-full-{uuid.uuid4().hex}"
    flags = checks.slop.sandbox_flags(name, extra_env=sorted(env.items()))
    flags[flags.index("--network=none")] = "--network=container:" + database
    flags[flags.index("--memory=2g")] = "--memory=4g"
    flags[flags.index("--tmpfs=/tmp:exec,size=1g,mode=1777")] = "--tmpfs=/tmp:exec,size=4g,mode=1777"
    args = [*flags, image, "sh", "-ec",
            checks.slop.container_prepare() + 'cd "$scratch/submission" || exit 125; exec "$@"', "sh", *command]
    with tempfile.TemporaryFile() as payload:
        with tarfile.open(fileobj=payload, mode="w") as archive:
            _stage(archive, "submission", files, 0o644)
            _stage(archive, "tools", tools, 0o555)
        payload.seek(0)
        return checks._execute(name, args, payload, timeout)


def go_result(result, required):
    return checks._go_result(result, required)
