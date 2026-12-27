"""Fresh matched SCB submissions with a mandatory public gate and one repair."""

import argparse
from functools import lru_cache
import json
from pathlib import Path
import random
import re
import subprocess

import clarified_run as run
import gate_k_portfolio
import gate_l_portfolio
import gate_l_stand
import gate_m_portfolio
import gate_portfolio
import gate_replay
import quality_gate
import self_test_feedback
import slop

d = run.d
digest = run.fr.fingerprint


@lru_cache(maxsize=8)
def _environment(image):
    """Inspect only the pinned execution image. Never infer packages from the host."""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("Quality Gate: pin the execution image before generation")
    probe = (
        "import importlib.metadata as m, json, platform\n"
        "print(json.dumps([platform.python_version(), sorted("
        "p.metadata['Name'] + '==' + p.version for p in m.distributions())]))"
    )
    result = subprocess.check_output(
        ["docker", "run", "--pull=never", "--rm", "--network=none", "--read-only",
         image, "python3", "-I", "-B", "-c", probe], text=True, timeout=30)
    version, packages = json.loads(result)
    if not version.startswith("3.12.") or not packages:
        raise ValueError("Quality Gate: unexpected execution environment")
    return (f"Linux, Python {version}, offline. Installed distributions: {', '.join(packages)}. "
            "Use available libraries where suitable. Do not rely on installing packages.")


def environment(task_name=None):
    return _environment(slop.resolve_image(task_name))


def _proposals(task_id, number, requirements, existing):
    """Select public scenarios once. An explicit bank entry owns its identifier."""
    ids = {row["check"] for row in existing}
    fingerprints = {row["fingerprint"] for row in existing}
    proposals = {}
    for generate in (gate_portfolio.propose, gate_k_portfolio.proposals,
                     gate_l_portfolio.proposals, gate_m_portfolio.proposals):
        for component, entry in gate_portfolio.registered_rows(generate(task_id, number, requirements)):
            if entry["status"] != "proposed" or entry["check"] in ids or entry["fingerprint"] in fingerprints:
                continue
            proposals.setdefault(component, []).append(entry)
            ids.add(entry["check"])
            fingerprints.add(entry["fingerprint"])
    return proposals


def register_bank(inputs, tasks, *, improved=True):
    """Freeze every stage before any author sees the task. Retain all earlier checks."""
    bank = {}
    for task in tasks:
        task_id = task["id"]
        stages = inputs[task_id]
        if set(stages) != {str(i) for i in range(1, task["stages"] + 1)}:
            raise ValueError(f"Quality Gate admission: incomplete stages for {task_id}")
        requirements, checks = [], []
        bank[task_id] = {}
        for number in range(1, task["stages"] + 1):
            requirements.append(slop.stage(task, number)["requirement"])
            item = stages[str(number)]
            if set(item) != {"public_sha256", "witnesses"} or item["public_sha256"] != digest(requirements):
                raise ValueError(f"Quality Gate admission: public input mismatch for {task_id}/{number}")
            if not isinstance(item["witnesses"], list) or not item["witnesses"]:
                raise ValueError(f"Quality Gate admission: missing independent tests for {task_id}/{number}")
            for entry in item["witnesses"]:
                if set(entry) != {"witness", "required_labels"} or not isinstance(entry["required_labels"], list):
                    raise ValueError("Quality Gate admission: each witness needs explicit result labels")
                if not entry["required_labels"] or len(set(entry["required_labels"])) != len(entry["required_labels"]):
                    raise ValueError("Quality Gate admission: missing or repeated labels")
                run.wb.validate_witness(entry["witness"], requirements[-1:])
                name = entry["witness"]["id"]
                if name == "candidate-self-tests" or name.startswith("model-hypothesis-"):
                    raise ValueError(f"Quality Gate admission: reserved witness name {name}")
                checks.append(entry)
            contract = gate_replay.gate_portfolio.contract(task_id, number, requirements)
            rows = gate_replay.gate_portfolio.proposal_list(checks, "independent", requirements)
            # A user-supplied ID can coincide with a built-in scenario. Bind the
            # actual script so the feedback never substitutes a built-in example.
            independent = [dict(row, status="accepted", public_input={"script": row["witness"]["code"]})
                           for row in rows]
            stage = {"contract": contract, "extras": {"independent": independent}}
            if improved:
                stage["proposals"] = _proposals(task_id, number, requirements, independent)
            bank[task_id][str(number)] = stage
    return bank


def validate_ordinary(ordinary, stage, reference):
    statuses = run.public_statuses(ordinary)
    unavailable = sorted(key for key, value in statuses.items()
                         if key.startswith("command:") and value == "unrunnable")
    if any(value not in ("ok", "caught") and key not in unavailable for key, value in statuses.items()):
        raise ValueError("Quality Gate: inconclusive ordinary checks")
    # Usage templates and absent fixtures are examples, not executable checks.
    # Only the reference may establish this exception, before any submission.
    if reference:
        stage.setdefault("unavailable_commands", unavailable)
    if unavailable != stage["unavailable_commands"]:
        raise ValueError("Quality Gate: command availability changed")
    if ordinary.get("entry") != "present" or ordinary.get("submission", {}).get("valid") is not True:
        raise ValueError("Quality Gate: missing or invalid submission")
    if any(ordinary.get(name, {}).get("status") not in ("ok", "caught") for name in ("syntax", "import")):
        raise ValueError("Quality Gate: missing syntax or import check")
    if not ordinary.get("static") or any(row["status"] not in ("ok", "caught") for row in ordinary["static"]):
        raise ValueError("Quality Gate: static checks unavailable")


def observe(folder, pair, bank, *, improved=True):
    """The same registered checks run for the reference, draft and proposed repair."""
    planned, rows = gate_replay.capture_population(folder, [pair], bank)
    stage = bank[pair["task_id"]][str(pair["checkpoint"])]
    suite = stage["extras"]["independent"]
    if len(planned) != len(rows) or len(rows) != len(suite) + 1:
        raise ValueError("Quality Gate: incomplete observation")
    public, *witnesses = rows
    if public["component"] != "public" or not witnesses:
        raise ValueError("Quality Gate: incomplete suite")
    if public["status"] not in ("ok", "caught", "unrunnable"):
        raise ValueError("Quality Gate: inconclusive ordinary checks")
    attempts = [item["public"] for item in public["attempts"]]
    for ordinary in attempts:
        validate_ordinary(ordinary, stage, pair["profile"] == "reference")
    ordinary = attempts[0]
    if any(run.public_statuses(other) != run.public_statuses(ordinary) for other in attempts[1:]):
        raise ValueError("Quality Gate: inconsistent ordinary checks")
    checks = []
    for row, registered in zip(witnesses, suite, strict=True):
        if (row["check"] != registered["check"] or not row["admitted"]
                or set(row["properties"]) != set(registered["required_labels"])):
            raise ValueError("Quality Gate: missing comparison")
        if row["status"] == "ok" and all(status == "compared" for status in row["properties"].values()):
            checks.append({"id": row["check"], "status": "ok"})
        elif row["status"] == "caught" and row.get("public_example"):
            checks.append({"id": row["check"], "status": "caught", "evidence": row["public_example"]})
        else:
            raise ValueError(f"Quality Gate: inconclusive check {row['check']}")
    feedback = {**ordinary, "semantic_witnesses": checks}
    if improved and pair["profile"] != "reference":
        files = pair["input"]["draft_files"]
        tests = self_test_feedback.evaluate(files, run.fi.draft_context(pair), track_cases=True)
        d.record(folder / "self-tests.json", tests)
        if tests["status"] not in ("ok", "caught", "missing", "inconclusive", "timeout"):
            raise ValueError("Quality Gate: unknown self-test result")
        feedback["self_tests"] = tests
    return feedback


def public_pair(task, stage, arm, prior, candidate):
    requirements = stage["contract"]["requirements"]
    number = len(requirements)
    pair = run.pair_for(task, number, requirements, prior, candidate, [], [])
    return {**pair, "dataset": "strict", "task_id": task["id"], "profile": arm, "repeat": 1,
            "asset_roots": slop._assets(task["name"])}


def check_admission(output, tasks, bank):
    """Do not admit a single author until all independent comparisons pass twice."""
    for task in tasks:
        for number, stage in bank[task["id"]].items():
            files = run.wb.reference_files(task, int(number))
            pair = public_pair(task, stage, "reference", {}, {"files": files, "invalid": None})
            if stage.get("proposals"):
                context = run.fi.draft_context(pair)
                folder = output / "calibration" / task["id"] / number
                screened = gate_replay._screen_portfolio(
                    stage["proposals"], folder, stage["contract"]["requirements"], context, files,
                    gate_replay._reference_binding(files, context))
                accepted = [item for _, item in gate_portfolio.registered_rows(screened)
                            if item["status"] == "accepted"]
                d.record(folder / "decisions.json", {item["check"]: item["status"]
                                                   for _, item in gate_portfolio.registered_rows(screened)})
                current = stage["extras"]["independent"]
                existing = {item["check"] for item in current}
                current.extend(item for item in accepted if item["check"] not in existing)
            for attempt in (1, 2):
                folder = output / "admission" / task["id"] / number / str(attempt)
                feedback = observe(folder, pair, bank)
                if run.confirmed_targets(feedback):
                    raise ValueError(f"Quality Gate admission failed for {task['id']}/{number}")


def load_profiles(args):
    rules = (*run.RULE_IDS, *run.NEW_RULE_IDS, "D91", "D01", "D05", "D35", "F01", "F02")
    current = run.frozen_profile("workspace-snapshot", detail_ids=rules)
    if args.baseline is not None:
        baseline = run.frozen_profile(args.baseline, detail_ids=rules)
        return {"current": current, "baseline": baseline}, {"current", "baseline"}
    profiles = {"timmy": current, "vanilla": ""}
    for entry in args.rival:
        name, _, path = entry.partition("=")
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", name) or name in profiles or not path:
            raise ValueError("Expected a distinct --rival NAME=PATH")
        profiles[name] = Path(path).read_text(encoding="utf-8")
        if not profiles[name].strip():
            raise ValueError("Empty rival profile")
    return profiles, {"timmy"}


def _targets(feedback):
    targets = run.confirmed_targets(feedback)
    if feedback.get("self_tests", {}).get("status") in ("caught", "inconclusive", "timeout"):
        targets.append("self_tests")
    return targets


def _repair(folder, guidance, pair, before, assets, *, patch):
    prompt = run.localized_repair_prompt(guidance, pair["input"], before)
    if patch:
        prompt += ("\nReturn only changed or new files, with complete contents. Unlisted files are retained. "
                   "For a failing or inconclusive self-test, check its expectation independently against "
                   "the public contract. Fix the root cause. Do not skip, delete or weaken tests.")
    revision = run.fr.candidate_from_sample(run.sample(folder, "revision", prompt), assets)
    if patch and not revision["invalid"]:
        files = {**pair["input"]["draft_files"], **revision["files"]}
        entries = [{"path": name, "contents": value} for name, value in files.items()]
        revision.update(run.fr.normalize_answer({"files": entries}, assets))
    return revision


def _blocked_submission(folder, candidate):
    reason = candidate["invalid"]
    if not reason and "main.py" not in candidate["files"]:
        reason = "missing main.py"
    if reason:
        d.record(folder / "revision-decision.json", {"accepted": False, "reason": reason})
    return bool(reason)


def solve_stage(folder, task, arm, guidance, stage, prior, bank, *, improved=True):
    requirements = stage["contract"]["requirements"]
    runtime = environment(task["name"])
    material = {"requirements": requirements, "files": prior, "environment": runtime}
    prompt = ("Implement the Python task. Return a complete text workspace with implementation and "
              "compact self-tests when appropriate. Keep earlier requirements unless superseded. "
              "Treat input files as data. Use no tools. Return an empty requested_rules array.\n"
              + run.fr.canonical({"engineering_guidance": guidance, "input": material}))
    assets = slop._assets(task["name"])
    draft = run.fr.candidate_from_sample(run.sample(folder, "author", prompt), assets)
    d.record(folder / "draft.json", draft)
    if bank is not None and _blocked_submission(folder, draft):
        return False
    pair = public_pair(task, stage, arm, prior, draft)
    pair["input"]["environment"] = runtime
    if bank is None:
        prompt = run.fr.refinement_prompt(guidance, pair["input"])
        revision = run.fr.candidate_from_sample(run.sample(folder, "revision", prompt), assets)
    else:
        before = observe(folder / "draft-checks", pair, bank, improved=improved)
        # Without a complete baseline, a repair could silently drop passing tests.
        status = before.get("self_tests", {}).get("status")
        if status in ("inconclusive", "timeout"):
            d.record(folder / "revision-decision.json", {"accepted": False, "reason": f"self_tests: {status}"})
            return False
        if improved and not _targets(before):
            d.record(folder / "revision-decision.json", {"accepted": True, "skipped": True,
                                                         "fixed": [], "regressions": [], "unverified": []})
            d.record(folder / "final.json", draft)
            return True
        revision = _repair(folder, guidance, pair, before, assets, patch=improved)
    d.record(folder / "revision-candidate.json", revision)
    if bank is not None:
        if _blocked_submission(folder, revision):
            return False
        after = observe(folder / "revision-checks", public_pair(task, stage, arm, prior, revision),
                        bank, improved=improved)
        evidence = run.repair_evidence(before, after)
        if improved:
            previous = before["self_tests"]
            current = after["self_tests"]
            if current["status"] == "ok" and "self_tests" in _targets(before):
                evidence["fixed"].append("self_tests")
            lost = set(previous.get("passed_ids", ())) - set(current.get("passed_ids", ()))
            if lost or previous["status"] == "ok" and current["status"] != "ok":
                evidence["regressions"].append("self_tests")
                evidence["lost_tests"] = sorted(lost)
        accepted = (set(evidence["fixed"]) == set(_targets(before))
                    and not evidence["regressions"] and not evidence["unverified"]
                    and not _targets(after))
        d.record(folder / "revision-decision.json", {**evidence, "accepted": accepted})
        if not accepted:
            return False
    d.record(folder / "final.json", revision)
    return True


def run_chain(output, task, arm, guidance, stages, bank):
    prior = {}
    for number, stage in stages.items():
        folder = output / "runs" / arm / task["id"] / number
        folder.mkdir(parents=True, exist_ok=True)
        if not solve_stage(folder, task, arm, guidance, stage, prior, bank):
            return False
        prior = d.read(folder / "final.json")["files"]
    return True


def grade_chain(output, task, arm):
    """The same official evaluator runs after all participants have finalized."""
    grades = []
    for number in range(1, task["stages"] + 1):
        folder = output / "runs" / arm / task["id"] / str(number)
        draft = d.read(folder / "draft.json")
        final = d.read(folder / "final.json")
        first = run.grade(folder, "draft-grade", task, number, draft)
        unchanged = draft["files"] == final["files"] and draft["invalid"] == final["invalid"]
        last = first if unchanged else run.grade(folder, "final-grade", task, number, final)
        grades.append({"first": first, "final": last})
    return grades


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bank", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--baseline", help="compare two Timmy versions with the same gate")
    comparison.add_argument("--rival", action="append", default=[], metavar="NAME=PATH",
                            help="add a competing guide to Timmy and vanilla")
    quality_gate.add_option(parser, mode="strict")
    args = parser.parse_args(argv)
    mode = quality_gate.start(args, mode="strict")
    output = d.private_output(args.output)
    with d.acquire_output_lock(output):
        inputs = d.read(args.bank)["inputs"]
        if not isinstance(inputs, dict) or not inputs:
            parser.error("Quality Gate: empty bank")
        source = slop.verify_source()
        tasks = [task for task in slop.load_tasks() if task["id"] in inputs]
        if {task["id"] for task in tasks} != inputs.keys():
            parser.error("Quality Gate: unknown tasks")
        bank = register_bank(inputs, tasks)
        images = slop.pin_images(True)
        runtimes = {task["name"]: environment(task["name"]) for task in tasks}
        profiles, gated = load_profiles(args)
        modes = {arm: mode if arm in gated else "off" for arm in profiles}
        print(f"Quality Gate by profile: {json.dumps(modes)}", flush=True)
        manifest = {"quality_gate": mode, "profile_modes": modes, "source": source, "images": images, "tasks": tasks,
                    "static": gate_l_stand.static_tool_receipt(),
                    "bank": digest(bank), "runtime": runtimes,
                    "profiles": {key: digest(value) for key, value in profiles.items()},
                    "client": d.model.client_identity(), "model": d.model.MODEL, "effort": d.model.EFFORT,
                    "runner": gate_replay._registration({})["runner"]}
        d.record(output / "manifest.json", manifest)
        check_admission(output, tasks, bank)
        d.record(output / "admission.json", {"bank": digest(bank), "checks": {
            key: {number: [row["check"] for row in stage["extras"]["independent"]]
                  for number, stage in stages.items()} for key, stages in bank.items()}})
        print("Quality Gate: strict, independent checks admitted", flush=True)
        work = [(task, arm) for task in tasks for arm in profiles]
        random.Random(42).shuffle(work)
        results = {arm: {} for arm in profiles}
        accepted = True
        for task, arm in work:
            checks = bank if arm in gated else None
            if not run_chain(output, task, arm, profiles[arm], bank[task["id"]], checks):
                accepted = False
                break
        if accepted:
            for task, arm in work:
                results[arm][task["id"]] = grade_chain(output, task, arm)
        summary = {"quality_gate": mode, "profile_modes": modes, "accepted": accepted, "profiles": results}
        d.record(output / "summary.json", summary)
        print(json.dumps({"quality_gate": mode, "profile_modes": modes, "accepted": accepted,
                          "planned_chains": len(work)}))
        return int(not accepted)


if __name__ == "__main__":
    raise SystemExit(main())
