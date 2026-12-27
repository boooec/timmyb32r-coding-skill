"""One matched SCB experiment. Keep private receipts outside the checkout."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import random
from statistics import mean
from threading import BoundedSemaphore

import strict_run as strict
import leaderboard_checks
import leaderboard_change
import judging
import quality_gate
import scoring
import self_test_feedback
import slop

run = strict.run
d = run.d
PILOT = ("env_manager",)
BOARD = ("cfgpipe", "circuit_eval", "file_merger", "l2m", "layered_config_synthesizer",
         "log_query", "migrate_configs", "xjq")
RIVALS = ("api", "ecc", "matt", "ousterhout")
AXES = ("correctness", "architecture", "readability", "reliability", "tests", "total")
JUDGE = judging.ABSOLUTE + """
Use the same criteria across submissions. For contracts, look for a legal call that
requires knowledge beyond the interface, such as a positional convention or prior
conversion. A caller-visible ambiguity belongs to contracts. A failure during
execution of a clear contract belongs to reliability. Penalize each cause only once.
For tests, distinguish a smoke test from a check that distinguishes two plausible
implementations. A 3 requires meaningful assertions on both normal and risky paths.
A 4 requires evidence that a plausible defect at a key boundary would be exposed.
"""
GUIDANCE = """For a consequential interface, write a plausible client call before
choosing the design. Can the client use it correctly from the signature and contract?
Check hidden assumptions about argument order, types, ownership, prior validation
and cleanup. Move the obligation into the implementation or make it explicit.
Try one likely change and locate every affected decision. Check equivalent inputs
through the public interface and compare all significant values after a round trip.
Use available libraries. Introduce a fallback only for a required deployment.
Test the boundary that distinguishes plausible interpretations of the contract."""


def compact_profile():
    """Keep both skills and their indexes, plus only the Python and design guidance."""
    index = "\n\n".join((run.REPO / path).read_text(encoding="utf-8") for path in run.PATHS)
    return index + "\n\n" + GUIDANCE


def profiles(pilot, rivals):
    current = run.frozen_profile("cb4a6c5", detail_ids=(
        *run.RULE_IDS, *run.NEW_RULE_IDS, "D91", "D01", "D05", "D35", "F01", "F02"))
    improved = compact_profile()
    if pilot:
        return {"current": current, "rules": improved, "gate": current, "timmy": improved}
    return {"timmy": improved, "vanilla": "", **{
        key: (rivals / (key + ".md")).read_text(encoding="utf-8") for key in RIVALS}}


def compared_cases(grade, expected):
    if grade.get("status") == "invalid_submission":
        return {key: False for key in expected}
    if not expected or grade["cases"].keys() != expected.keys() or "skipped" in grade["cases"].values():
        raise ValueError("Missing or unexpected external cases")
    return {key: status == "pass" for key, status in grade["cases"].items()}


def evaluate(folder, task, arm, stage, reference):
    candidate = d.read(folder / "final.json")
    draft = d.read(folder / "draft.json")
    first = run.grade(folder, "draft-grade", task, 1, draft)
    last = first if draft["files"] == candidate["files"] else run.grade(
        folder, "final-grade", task, 1, candidate)
    before = compared_cases(first, reference)
    after = compared_cases(last, reference)
    pair = strict.public_pair(task, stage, arm, {}, candidate)
    test_path = folder / "test.json"
    if not test_path.exists():
        d.record(test_path, self_test_feedback.evaluate(candidate["files"], run.fi.draft_context(pair)))
    own = d.read(test_path)["status"] == "ok"
    files = candidate["files"]
    compiled = "main.py" in files
    try:
        for name, source in files.items():
            if name.endswith(".py"):
                compile(source, name, "exec")
    except (SyntaxError, ValueError, OverflowError):
        compiled = False
    packet = {"task": stage["contract"]["requirements"][0], "submission": judging.anonymous(files)}
    axis = d.model.shape(score={"type": "integer", "enum": list(range(5))}, reason="string")
    schema = d.model.shape(**dict.fromkeys(judging.AXES, axis), en="string", ru="string")
    verdict = run.sample(folder, "judge", JUDGE + run.fr.canonical(packet), schema)
    scores = scoring.score({"first": after, "compiled": compiled, "selftest": own}, verdict["answer"])
    return {**scores, "cases": len(after), "first": sum(before.values()), "passed": sum(after.values()),
            "gained": sum(after[k] and not before[k] for k in after),
            "lost": sum(before[k] and not after[k] for k in after), "own": own}


def summarize(rows):
    if not rows:
        raise ValueError("Empty leaderboard")
    report = {}
    for arm in sorted({r["arm"] for r in rows}):
        entries = [r for r in rows if r["arm"] == arm]
        admitted = [r for r in entries if r["admitted"]]
        count = len(entries)
        green = sum(r["passed"] == r["cases"] for r in admitted)
        cost = sum(r["output_tokens"] for r in entries)
        detected = [r for r in admitted if r.get("signal") and r["first"] < r["cases"]]
        report[arm] = {
            "detected_red": len(detected),
            "red_drafts": sum(r["first"] < r["cases"] for r in admitted),
            "blocked": count - len(admitted),
            **{axis: mean(r.get(axis, 0) for r in entries) for axis in AXES},
            "attempts": count, "admitted": len(admitted), "green": green,
            "both": sum(r["own"] and r["passed"] == r["cases"] for r in admitted),
            "first_green": sum(r["first"] == r["cases"] for r in admitted),
            "own": sum(r["own"] for r in admitted),
            "output_tokens": cost, "input_tokens": sum(r["input_tokens"] for r in entries),
            "green_per_million": green * 1_000_000 / cost if cost else None,
            **{key: sum(r.get(key, 0) for r in entries) for key in ("first", "passed", "cases", "gained", "lost")},
        }
    return report


def run_trial(folder, task, arm, guide, bank, reference, pilot):
    stage = bank[task["id"]]["1"]
    folder.mkdir(parents=True, exist_ok=True)
    gated = pilot or arm == "timmy"
    improved = arm in ("gate", "timmy")
    admitted = strict.solve_stage(folder, task, arm, guide, stage, {}, bank if gated else None,
                                  improved=improved if gated else True)
    row = {"arm": arm, "task": task["id"], "admitted": admitted}
    if admitted:
        row.update(evaluate(folder, task, arm, stage, reference))
        if pilot:
            row["change"] = leaderboard_change.measure(folder, task, d.read(folder / "final.json"))
    if gated:
        decision = d.read(folder / "revision-decision.json")
        row["signal"] = not decision.get("skipped", False) if improved else bool(decision.get("fixed"))
    for key in ("input_tokens", "output_tokens"):
        row[key] = sum(d.read(p)["usage"][key] for p in (folder / "author.json", folder / "revision.json")
                       if p.exists())
    print(arm, task["id"], "admitted" if admitted else "blocked", row.get("passed"), flush=True)
    return d.record(folder / "result.json", row)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rivals", type=Path)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=1)
    quality_gate.add_option(parser, mode="strict")
    args = parser.parse_args(argv)
    quality_gate.start(args, mode="strict")
    if min(args.jobs, args.repeats) < 1 or not args.pilot and not args.rivals:
        parser.error("Provide positive counts and rival profiles for the leaderboard")
    output = d.private_output(args.output)
    with d.acquire_output_lock(output):
        source = slop.verify_source()
        images = slop.pin_images(True)
        names = PILOT if args.pilot else BOARD
        tasks = [dict(t, stages=1) for t in slop.load_tasks() if t["name"] in names]
        if len(tasks) != len(names):
            raise ValueError("Missing tasks")
        original = None if args.pilot else d.read(args.rivals / "inputs2.json")["inputs"]
        inputs = leaderboard_checks.inputs(tasks, original)
        bank = leaderboard_checks.clarify(strict.register_bank(inputs, tasks))
        original_bank = strict.register_bank(inputs, tasks, improved=False) if args.pilot else None
        guides = profiles(args.pilot, args.rivals)
        modes = {arm: "strict" if args.pilot or arm == "timmy" else "off" for arm in guides}
        print("Quality Gate by profile", modes, flush=True)
        d.record(output / "manifest.json", {"source": source, "images": images,
                 "bank": strict.digest(bank), "control": strict.digest(original_bank), "profiles": {k: strict.digest(v) for k, v in guides.items()},
                 "modes": modes, "model": d.model.MODEL, "effort": d.model.EFFORT,
                 "runner": strict.gate_replay._registration({})["runner"],
                 "static": strict.gate_l_stand.static_tool_receipt(), "tasks": tasks,
                 "repeats": args.repeats, "jobs": args.jobs})
        run.model_slots = BoundedSemaphore(args.jobs)
        run.docker_slots = BoundedSemaphore(4)
        strict.check_admission(output / "admission", tasks, bank)
        if original_bank is not None:
            strict.check_admission(output / "control", tasks, original_bank)
        d.record(output / "activated.json", {"bank": strict.digest(bank),
                 "checks": {key: [item["check"] for item in stages["1"]["extras"]["independent"]]
                            for key, stages in bank.items()}})
        d.record(output / "calibration.json", leaderboard_checks.calibrate(tasks, bank))
        references = {}
        for task in tasks:
            files = run.wb.reference_files(task, 1)
            grade = run.grade(output / "reference" / task["id"], "reference", task, 1,
                              {"files": files, "invalid": None})
            if not grade["total"] or grade["passed"] != grade["total"]:
                raise ValueError("External reference failure")
            references[task["id"]] = grade["cases"]
        print("Quality Gate: strict, reference checks passed", flush=True)
        work = [(n, task, arm) for n in range(1, args.repeats + 1) for task in tasks for arm in guides]
        random.Random(42).shuffle(work)

        def trial(entry):
            n, task, arm = entry
            folder = output / "runs" / str(n) / arm / task["id"]
            selected = original_bank if arm in ("current", "rules") else bank
            return run_trial(folder, task, arm, guides[arm], selected, references[task["id"]], args.pilot)

        with ThreadPoolExecutor(args.jobs) as executor:
            rows = list(executor.map(trial, work))
        report = summarize(rows)
        d.record(output / "summary.json", {"rows": rows, "summary": report})
        print(report)


if __name__ == "__main__":
    main()
