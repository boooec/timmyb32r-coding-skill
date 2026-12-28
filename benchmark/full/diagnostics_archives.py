"""Recheck the public short-task inputs and the judgments actually retained in the checkout."""

import hashlib
import runpy
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from bench import experiment, holdout, pairs, practice


ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "bench"


def _published(path, prefix):
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    excerpt = [line for line in lines if line.startswith(prefix)]
    if not excerpt:
        raise ValueError(f"Нет опубликованных итогов в {path}")
    return {"source": path, "published": excerpt}


def practice_sets():
    rules = tomllib.loads((ROOT / "tools/rules.toml").read_text(encoding="utf-8"))
    counts = {}
    for name in ("synthetic", "history", "regressions", "losses"):
        cases = practice.loss_cases() if name == "losses" else practice.load_unique(practice.SUITE / f"{name}.json")
        indexed = practice.validate_cases(cases, rules.keys(), full=name in ("synthetic", "history"))
        counts[name] = len(indexed)
    if counts != dict(synthetic=936, history=936, regressions=11, losses=43):
        raise ValueError("Изменился состав коротких заданий")
    return {
        "summary": (
            f"Проверены условия и критерии {counts['synthetic']} синтетических, {counts['history']} исторических "
            f"и {counts['regressions']} дополнительных заданий, а также {counts['losses']} регрессий. "
            "По регрессиям доступны только опубликованные итоги из bench/losses.md."
        ),
        "details": {"tasks": counts, "losses": _published("bench/losses.md", "| ")},
    }


def example_pairs():
    inputs, key = pairs.prepare(13, None)
    if len(inputs) != 472 or len(key["ids"]) != 234:
        raise ValueError("Изменился состав пар примеров")
    votes = {}
    for phase, options in (("initial", ["--initial"]), ("final", [])):
        text = subprocess.check_output(
            [sys.executable, "-I", "-B", BENCH / "screen.py", "score", *options],
            cwd=ROOT, text=True, timeout=60,
        )
        votes[phase] = text.splitlines()
    return {
        "summary": (
            f"Проверены обе стороны {len(inputs) // 2} пар. Пересчитаны голоса на прежних примерах. "
            f"Первый прогон. {votes['initial'][0]} Повтор. {votes['final'][0]}"
        ),
        "details": {"examples": len(inputs), "rules": len(key["ids"]), "archived_votes": votes},
    }


def decisions():
    run = runpy.run_path(str(ROOT / "tests/run_rules.py"))
    cases = run["read_cases"](ROOT / "tests/rules")
    sheets = {}
    for path in (run["CURRENT_ANSWERS"], *run["ARCHIVES"]):
        version = run["answer_version"](path)
        selected = run["HISTORY"]["historical_cases"](cases, version=version)
        packets, tests = run["prepare"](selected)
        answers = run["read_answers"](path, packets, tests)
        result = unittest.TestResult()
        run["suite"](tests, answers).run(result)
        if result.testsRun != len(selected) or result.errors or result.skipped:
            raise ValueError(f"Неполная проверка ведомости {path.name}")
        sheets[path.name] = {
            "version": version, "total": result.testsRun,
            "missed": [test.id().rsplit("test_", 1)[-1] for test, _ in result.failures],
        }
    latest = sheets[run["CURRENT_ANSWERS"].name]
    if latest["total"] != 207:
        raise ValueError("Ожидалось 207 заданий на выбор решения")
    return {
        "status": "failed" if any(sheet["missed"] for sheet in sheets.values()) else "passed",
        "summary": (
            f"В последней сохранённой ведомости совпали {latest['total'] - len(latest['missed'])} "
            f"из {latest['total']} ответов. Ещё {len(sheets) - 1} ведомостей проверены по ключам своих редакций."
        ),
        "details": sheets,
    }


def repairs():
    compare = runpy.run_path(str(ROOT / "tests/repair/compare.py"))
    run = compare["RUN"]
    cases = run["read_cases"]()
    current = run["packets"](cases)
    original = run["packets"](run["historical_cases"](cases))
    scores = {}
    for name, groups, table in (
        ("OBSERVED", original, "results.md"),
        ("INITIAL", current, "initial207.md"),
        ("MIDDLE", current, "middle207.md"),
        ("PUBLISHED", current, "results207.md"),
        ("FOCUSED", run["focus_group"](current), "focused.md"),
    ):
        folder = run[name]
        panels = [run["score"](folder, groups, panel) for panel in run["PANELS"]]
        if run["report_table"](groups, *panels, folder=folder.name) != run["read"](run["HERE"] / table):
            raise ValueError(f"Изменилась таблица {table}")
        scores[folder.name] = panels
    comparisons = {}
    for name, table in (("intermediate", "intermediate.md"), ("retest", "changes.md")):
        with tempfile.TemporaryDirectory() as work:
            panels = compare["compare"](Path(work), original, run["OBSERVED"], run["HERE"] / name)
        if compare["table"](original, *panels, name) != run["read"](run["HERE"] / table):
            raise ValueError(f"Изменилась таблица {table}")
        comparisons[name] = [{key: vars(grades) for key, grades in panel.items()} for panel in panels]
    first, second = scores[run["PUBLISHED"].name]
    accepted = {arm: sum(row[arm] == "F" for row in first.values()) for arm in run["ARMS"]}
    agreed = sum(first[key][arm] == second[key][arm] for key in first for arm in run["ARMS"])
    return {
        "summary": (
            f"Пересчитаны две оценки по трём сериям из {len(first)} заданий, {len(scores['focused'][0])} спорным "
            f"случаям и прежним {len(scores['observed'][0])} заданиям с двумя сравнениями. "
            f"В последней полной серии основная оценка F у {accepted['style']} ответов со скиллом и "
            f"{accepted['base']} без него. Совпало {agreed} из {len(first) * len(run['ARMS'])} оценок."
        ),
        "details": {"scores": scores, "comparisons": comparisons},
    }


def rubric():
    scores = experiment.score(BENCH / "observed/misses.json")
    if len(scores) != len(experiment.LANGUAGES) * len(experiment.PROFILES):
        raise ValueError("Неполная ведомость коротких ответов")
    return {
        "summary": f"Пересчитаны {len(scores)} архивных ведомостей по критериям корректности и стиля.",
        "details": {"scores": scores},
    }


def review():
    scores = {}
    for name, fixture in (
        ("published", "holdout_cases"), ("current", "holdout_cases"),
        ("hard", "holdout_hard_cases"), ("protocol", "protocol_cases"),
    ):
        path = BENCH / f"{fixture}.json"
        cases = holdout.load_cases(path)
        record = holdout.load_object(BENCH / f"holdout-results/{name}.json")
        if name == "protocol":
            scores[name] = {"with": holdout.score(cases, record)}
        else:
            if hashlib.sha256(path.read_bytes()).hexdigest() != record["metadata"]["cases_sha256"]:
                raise ValueError(f"Изменились условия ревью {name}")
            scores[name] = {arm: holdout.score(cases, record[arm]) for arm in ("with", "without")}
    detected = []
    for name in ("current", "hard", "protocol"):
        result = scores[name]["with"]
        found = result["true_positives"]
        detected.append(f"{found}/{found + result['missed_defects']}")
    return {
        "summary": (
            "Пересчитаны сохранённые замечания двух серий основного ревью, усложнённого набора "
            f"и проверки контрактов. В последней основной, усложнённой и контрактной сериях "
            f"со скиллом найдено соответственно {', '.join(detected)} размеченных дефектов."
        ),
        "details": scores,
    }


def review_tasks():
    quality = holdout.load_cases(BENCH / "quality_review_cases.json")
    path = BENCH / "diagnostic_review_cases.json"
    diagnostic = holdout.load_cases(path)
    adjudication = holdout.load_object(ROOT / "benchmark/diagnostic/review_adjudications.json")
    if hashlib.sha256(path.read_bytes()).hexdigest() != adjudication["cases_sha256"]:
        raise ValueError("Изменились парные задания ревью")
    counts = {"quality": len(quality), "diagnostic": len(diagnostic)}
    for name in ("steps", "plans"):
        rows = holdout.load_object(BENCH / f"review_{name}.json")
        if not all(isinstance(row, list) and len(row) == 3 and all(isinstance(v, str) and v for v in row)
                   for row in rows):
            raise ValueError(f"Неверные задания ревью {name}")
        counts[name] = len(rows)
    if counts != dict(quality=16, diagnostic=36, steps=14, plans=6):
        raise ValueError("Изменился состав заданий на ревью")
    return {
        "summary": (
            f"Проверены рубрики {counts['quality']} регрессионных и {counts['diagnostic']} диагностических "
            f"фрагментов, {counts['steps']} ситуаций выбора действия и {counts['plans']} вопросов о плане. "
            "Исторические числа прочитаны из TESTS.md и docs/review-steps.md."
        ),
        "details": {
            "tasks": counts,
            "published": [_published("TESTS.md", "[Парные проверки ревью]"),
                          _published("docs/review-steps.md", ("В разовом прогоне", "В первом опыте"))],
        },
    }
