"""Independent first-stage checks and public clarifications for the leaderboard."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from textwrap import dedent

import gate_calibration
import public_witness_bank
import slop
from feedback_run import fingerprint


def scenario(name, requirement, description, code):
    witness = {"id": name, "requirement": requirement, "description": description,
               "code": dedent(code).strip()}
    return {"witness": witness, "required_labels": ["result"]}


CHECKS = {
    "env_manager": [
        scenario("filter-intersection", "applies as intersection with", "Plan only selected modules on the requested OS.", r'''
            import json
            from pathlib import Path
            for name, os_name in (("desk", "macos"), ("build", "linux"), ("extra", "linux")):
                folder = Path("rig", name)
                folder.mkdir(parents=True)
                payload = {"version": "1", "schema": "module", "os": {"name": os_name}}
                (folder / "module.json").write_text(json.dumps(payload))
            result = run_cli("plan", "rig", "--os", "linux", "--module", "desk", "--module", "build",
                             expected_returncode=0)
            observed = [module["name"] for module in json.loads(result.stdout)["modules"]]
            check(observed == ["build"], ["build"], observed, label="result")
        '''),
        scenario("validation-consistency", "must be exactly the same JSON envelope",
                 "Validation errors remain visible when planning a filtered subset.", r'''
            import json
            from pathlib import Path
            Path("rig").mkdir()
            Path("rig/fault.json").write_text('{"version": "1", "schema": "unknown"}')
            validation = run_cli("validate", "rig", expected_returncode=1)
            plan = run_cli("plan", "rig", "--module", "elsewhere", expected_returncode=1)
            payload = json.loads(validation.stdout)
            expected = ["validation_failed", payload, False]
            error = json.loads(plan.stderr)
            observed = [error["error"], error["details"], payload["valid"]]
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "cfgpipe": [
        scenario("invalid-source", "If parsing fails, resolution halts immediately",
                 "A malformed available value is an error even with a valid override.", r'''
            from pathlib import Path
            Path("schema.json").write_text('{"limit":{"type":"integer","default":"bad","arg":"limit"}}')
            result = run_cli("schema.json", "--limit=12")
            observed = [result.returncode != 0, not result.stdout.strip(), "limit" in result.stderr]
            expected = [True, True, True]
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "circuit_eval": [
        scenario("nested-arity", "Wrong arity", "Check fan-in inside nested expressions.", r'''
            from pathlib import Path
            import json
            Path("design.circ").write_text("input a b\noutput y\ny = OR(AND(a),b)\n")
            result = run_cli("check", "design.circ", "--json")
            observed = [result.returncode != 0, json.loads(result.stdout).get("error", {}).get("type")]
            expected = [True, "ArityError"]
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "file_merger": [
        scenario("bounded-sort", "Tool must handle inputs exceeding", "Sort wide rows across batches and clean up temporary files.", r'''
            from pathlib import Path
            import csv
            import hashlib
            Path("scratch").mkdir()
            rows = [(str(i % 7), str(i) + "x" * 8000) for i in range(220)]
            with open("in.csv", "w") as stream:
                writer = csv.writer(stream)
                writer.writerow(["key", "payload"])
                writer.writerows(rows)
            run_cli("--key", "key", "--output", "out.csv", "--memory-limit-mb", "1",
                    "--temp-dir", "scratch", "in.csv", expected_returncode=0)
            def digest(items):
                return hashlib.sha256(repr(items).encode()).hexdigest()
            with open("out.csv") as stream:
                actual = [tuple(row) for row in csv.reader(stream)]
            ordered = sorted(rows, key=lambda row: int(row[0]))
            expected = [digest([("key", "payload")] + ordered), True]
            observed = [digest(actual), not any(Path("scratch").iterdir())]
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "l2m": [
        scenario("body-boundary", "keep only text between", "Preserve the line boundary before the first body character.", r'''
            from pathlib import Path
            Path("note.tex").write_text("header\n\\begin{document}\n  left  right \n\\end{document}\nfooter")
            run_cli("note.tex", expected_returncode=0)
            observed = Path("note.md").read_text().rstrip("\n")
            expected = "\nleft  right"
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "layered_config_synthesizer": [
        scenario("replace-array", "Arrays replace wholesale", "Replace a list while preserving adjacent keys.", r'''
            from pathlib import Path
            import json
            Path("base.yaml").write_text("experiment_name: plan\ntraining: {steps: [1, 2], bias: false}\nresources: {profile: small}\n")
            Path("overrides").mkdir()
            Path("overrides/defaults.yaml").write_text("{}")
            Path("flags.json").write_text('{"training":{"steps":[3]}}')
            Path("env.list").touch()
            Path("out").mkdir()
            run_cli("--base", "base.yaml", "--overrides", "overrides", "--flags", "flags.json",
                    "--env", "env.list", "--out", "out", expected_returncode=0)
            observed = json.loads(Path("out/final_spec.json").read_text())["training"]
            expected = {"steps": [3], "bias": False}
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "log_query": [
        scenario("number-vs-bool", "Booleans support only", "Keep JSON booleans distinct from numbers.", r'''
            from pathlib import Path
            import json
            Path("events.ndjson").write_text('{"x":true,"id":2}\n{"x":1,"id":3}\n')
            result = run_cli("--log-file", "events.ndjson", "--query", "SELECT id FROM logs WHERE x = 1",
                             expected_returncode=0)
            observed = json.loads(result.stdout)
            expected = [{"id": 3}]
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
    "migrate_configs": [
        scenario("preserve-neighbours", "nested objects are merged recursively", "Read the migrated document independently and compare untouched values and types.", r'''
            from pathlib import Path
            import json
            Path("cfg").mkdir()
            config = Path("cfg/settings.json")
            config.write_text('{"network":{"mode":"old","ports":[2,1],"active":true,"fallback":null}}')
            rule = {"type":"merge_data", "glob":"**/*", "data":{"network":{"mode":"new"}}}
            Path("rules.json").write_text(json.dumps({"change":rule}))
            run_cli("rules.json", "cfg", expected_returncode=0)
            observed = json.loads(config.read_text())
            expected = {"network":{"mode":"new","ports":[2,1],"active":True,"fallback":None}}
            check(json.dumps(observed, sort_keys=True) == json.dumps(expected, sort_keys=True),
                  expected, observed, label="result")
        '''),
    ],
    "xjq": [
        scenario("xpath-equivalence", "XPath 1.0", "Grouping an expression must preserve the matched attribute values.", r'''
            document = '<doc><record name="Ada"/><record name="Bo"/></doc>'
            observed = [run_cli(query, input=document, expected_returncode=0).stdout.splitlines()
                        for query in ("//record/@name", "(//record/@name)")]
            expected = [["Ada", "Bo"], ["Ada", "Bo"]]
            check(observed == expected, expected, observed, label="result")
        '''),
    ],
}

# Each change is confined to the evaluator's copy of the pinned implementation.
MUTATIONS = {
    "filter-intersection": ("rig.py", "if requested_modules and module_name not in requested_modules:",
                            "if False:"),
    "validation-consistency": ("rig.py", '"details": outcome.payload', '"details": {}'),
    "invalid-source": ("cfgpipe.py", "raise CfgpipeError(\n                f\"parse failure", "continue\n            raise CfgpipeError(\n                f\"parse failure"),
    "nested-arity": ("circuit/validator.py", "_check_expression(arg, signal_names, filename)", "pass"),
    "bounded-sort": ("merger/runs.py", "return -1 if self.line_number < other.line_number else 1",
                     "return 1 if self.line_number < other.line_number else -1"),
    "body-boundary": ("l2m.py", "return body", "return body.lstrip()"),
    "replace-array": ("synth_configs.py", 'if existing_type == "array" and incoming_type == "array":\n            clone = copy.deepcopy(incoming)',
                      'if existing_type == "array" and incoming_type == "array":\n            clone = existing + incoming'),
    "number-vs-bool": ("logql/executor.py", "return isinstance(left, bool) and isinstance(right, bool)", "return True"),
    "preserve-neighbours": ("migrate.py", "if deep_merge(target[key], value):", "if deep_merge(target[key], value):\n                target[key] = value"),
    "xpath-equivalence": ("xjq.py", "result = root.xpath(query)", "result = [] if query.startswith('(') else root.xpath(query)"),
}

CLARIFICATIONS = {
    "cfgpipe": ("Read available sources in the order default, env, file, arg. Validate each available "
                "value immediately and stop at the first parse failure. The last valid available source "
                "wins. Trim whitespace around file contents only. Boolean inputs are true and false "
                "case-insensitively without surrounding whitespace."),
    "file_merger": ("Boolean cells use true, false (case-insensitive), 1 and 0. Other spellings "
                    "are invalid when casting to bool. Apply the specified cast failure policy."),
    "layered_config_synthesizer": ("The output directory may be absent. Create it if needed. "
                                   "A missing, null, empty or whitespace-only experiment_name "
                                   "is a missing key (MISSING_KEY)."),
    "log_query": ("The listed keywords are reserved in identifier positions, including field names. "
                  "A keyword cannot be selected as a field."),
    "migrate_configs": ("For INI only, serialize a nested list or mapping used as an option value "
                        "with Python literal notation, including Python booleans and single quotes "
                        "for simple strings. Keep the insertion order of mapping keys."),
    "l2m": ("The body starts immediately after the opening marker. A newline immediately following "
            "that marker is part of the body and participates in blank-line normalization."),
}


def inputs(tasks, original=None):
    """Preserve pre-registered checks and bind additional scenarios to the public source."""
    selected = {}
    for task in tasks:
        if task["stages"] != 1:
            raise ValueError("Leaderboard checks require a first-stage task")
        task_id = task["id"]
        requirement = slop.stage(task, 1)["requirement"]
        stage = {"public_sha256": fingerprint([requirement]), "witnesses": []}
        if original and task_id in original:
            stage = deepcopy(original[task_id]["1"])
        stage["witnesses"].extend(deepcopy(CHECKS[task["name"]]))
        selected[task_id] = {"1": stage}
    return selected


def clarify(bank):
    """Apply the same public amendment to all profiles before either author call."""
    for task_id, stages in bank.items():
        name = task_id.removeprefix("scb-").replace("-", "_")
        if name in CLARIFICATIONS:
            contract = stages["1"]["contract"]
            amendment = CLARIFICATIONS[name]
            contract["requirements"][0] += "\n\n## Leaderboard clarification v1\n" + amendment
            contract["clarifications"] = {"version": "v1", "source": slop.REVISION}
    return bank


def calibrate(tasks, bank):
    """Require a reproducible semantic difference on a clean reference and a mutant."""
    def measure(task):
        stage = bank[task["id"]]["1"]
        context = public_witness_bank.reference_context(task, 1, stage["contract"]["requirements"])
        files = public_witness_bank.reference_files(task, 1)
        result = {}
        for row in stage["extras"]["independent"]:
            name = row["check"]
            if name not in MUTATIONS:
                continue
            path, before, after = MUTATIONS[name]
            if files[path].count(before) != 1:
                raise ValueError(f"{name}: ambiguous mutation on pinned reference")
            mutant = {**files, path: files[path].replace(before, after)}
            contrast = gate_calibration.compare_mutation(
                files, mutant, context, row["witness"], row["required_labels"])
            failure = contrast["mutation"]
            if not failure or failure["status"] != "caught" or failure["fact"]["phase"] != "semantic":
                raise ValueError(f"{name}: no stable semantic difference: {contrast}")
            result[name] = contrast
        return task["id"], result

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(measure, tasks))
