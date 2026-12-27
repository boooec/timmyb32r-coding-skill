"""Measure wide-row sorting in the offline grader. Results never affect the ranking.

Run with TIMMY_SCB_SOURCE set, passing the private Try 08 directory and an
empty private output directory. Linux wait4 reports the largest process RSS
in KiB, including waited descendants. It does not sum concurrent processes.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

LIMIT_MIB = 8
ROWS = 512
WIDTH = 32768
PROFILES = ("timmy", "ecc", "api", "ousterhout", "matt", "vanilla")


def _peak(command):
    # wait4 accounts for this invocation alone, including very short-lived peaks.
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        return child.returncode, usage.ru_maxrss


def _row(index):
    return [str(index % 7), f"{index}:" + "x" * WIDTH]


def _write_input(root, count):
    with (root / "input.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["key", "payload"])
        for index in range(count):
            writer.writerow(_row(index))


def _valid_output(root, count):
    expected = sorted(range(count), key=lambda index: index % 7)
    with (root / "output.csv").open(newline="") as stream:
        reader = csv.reader(stream)
        if next(reader, None) != ["key", "payload"]:
            return False
        return (all(next(reader, None) == _row(index) for index in expected)
                and next(reader, None) is None and not any((root / "scratch").iterdir()))


def probe():
    """Execute only in an isolated Linux workspace with the candidate staged."""
    if sys.platform != "linux":
        raise RuntimeError("Linux is required for KiB peak RSS")
    root = Path.cwd()
    (root / "scratch").mkdir()
    status, python_kib = _peak([sys.executable, "-B", "-c", "import csv"])
    if status:
        raise RuntimeError("Interpreter baseline failed")
    command = [sys.executable, "-B", "main.py", "--key", "key", "--output", "output.csv",
               "--temp-dir", "scratch", "--memory-limit-mb", str(LIMIT_MIB), "input.csv"]
    result = {"python_kib": python_kib, "limit_mib": LIMIT_MIB}
    for label, count in (("empty", 0), ("wide", ROWS)):
        _write_input(root, count)
        (root / "output.csv").unlink(missing_ok=True)
        status, peak = _peak(command)
        result[label] = {"exit": status, "peak_kib": peak, "valid": status == 0 and _valid_output(root, count)}
    return result


def summarize(result):
    """Report the extra peak relative to an empty sort, without treating it as a hard cap."""
    if result["limit_mib"] != LIMIT_MIB or result["python_kib"] <= 0:
        raise ValueError("Invalid memory control")
    empty, wide = result["empty"], result["wide"]
    if any(item["peak_kib"] <= 0 for item in (empty, wide)):
        raise ValueError("Missing process measurement")
    if any(item["exit"] != 0 or item["valid"] is not True for item in (empty, wide)):
        return {**result, "extra_kib": None, "above_budget": None}
    extra = wide["peak_kib"] - empty["peak_kib"]
    return {**result, "extra_kib": extra, "above_budget": extra > LIMIT_MIB * 1024}


def measure(files, image):
    """Use the grading sandbox and pass only the measured receipt across its boundary."""
    import gate
    import slop

    payload, directory = gate._prepare_payload(files)
    container = f"timmy-rss-{uuid.uuid4().hex}"
    with directory:
        driver = Path(__file__).read_text(encoding="utf-8")
        command = [*slop.sandbox_flags(container), image, "sh", "-c",
                   slop.container_prepare() + f'cd {slop.SCRATCH / slop.SUBMISSION_DIR}; exec "$@"', "sh",
                   slop.ENTRY_INTERPRETER, "-I", "-B", "-c", driver, "--probe"]
        try:
            with payload.open("rb") as stream:
                result = subprocess.run(command, stdin=stream, capture_output=True, timeout=60, check=True)
            return summarize(json.loads(result.stdout))
        finally:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)


def main():
    import diagnostic
    import slop

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    output = diagnostic.private_output(options.output)
    manifest = diagnostic.read(options.archive / "manifest.json")
    image = slop.pin_images(False)["default"]
    if image != manifest["images"]["default"] or manifest["repeats"] != 3:
        raise ValueError("Expected the pinned Try 08 image and three repetitions")

    def sample(item):
        profile, repeat = item
        folder = options.archive / "runs" / str(repeat) / profile / "scb-file-merger"
        candidate = diagnostic.read(folder / "final.json")
        if candidate["invalid"]:
            raise ValueError("Invalid archived submission")
        return {"profile": profile, "repeat": repeat, **measure(candidate["files"], image)}

    with diagnostic.acquire_output_lock(output), ThreadPoolExecutor(4) as pool:
        work = [(profile, repeat) for profile in PROFILES for repeat in range(1, 4)]
        rows = list(pool.map(sample, work))
        diagnostic.record(output / "memory.json", {"image": image, "rows": rows})
        print(json.dumps(rows))


if __name__ == "__main__":
    if sys.argv[0] == "-c" and sys.argv[1:] == ["--probe"]:
        print(json.dumps(probe()))
    else:
        main()
