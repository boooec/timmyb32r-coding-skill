"""Replay the bundled historical submissions in the public offline sandbox."""

import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1] / "diagnostic"
_JOBS = "2"
_DRAFTS = 189


def _command(script, *args):
    # Keep the original conditions in the child, including the absence of the
    # later SCB clarifications. Live tasks can run in parallel in the parent.
    env = os.environ.copy()
    for key in ("TIMMY_SCB_CLARIFICATIONS", "TIMMY_SCB_PILOT_NATIVE", "TIMMY_SCB_IMAGE",
                "TIMMY_CLIENT", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    result = subprocess.run(
        [sys.executable, "-B", script, *args], cwd=ROOT, env=env, capture_output=True, text=True,
    )
    if result.returncode not in (0, 1) or (result.returncode and not result.stdout.strip()):
        raise RuntimeError(f"Сбой {script}, код {result.returncode}")
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    if any(row.get("quality_gate") != "diagnostic" for row in rows):
        raise ValueError(f"Неполный ответ {script}")
    return result.returncode, rows


def capture(directory):
    directory.mkdir(mode=0o700, exist_ok=True)
    plan = directory / "plan.json"
    output = directory / "capture"
    observations = output / "observations.json"
    if not plan.exists():
        if output.exists():
            raise ValueError("У существующего повтора отсутствует план")
        _command("gate_replay.py", "--register-public", "--plan", plan, "--jobs", _JOBS)
    if not observations.exists():
        code, (result,) = _command("gate_replay.py", "--plan", plan, "--output", output, "--capture-only")
        if code or result["status"] == "BLOCKED":
            return {"status": "pending", "summary": (
                f"Ожидается продолжение повтора. Получены наблюдения для {result.get('drafts', 0)} "
                f"из {_DRAFTS} сдач. Причины остановки сохранены в каталоге повтора."
            )}
        if result["status"] != "awaiting_assessment" or result["drafts"] != _DRAFTS:
            raise ValueError("Неполный повтор публичного гейта")
    code, (report,) = _command("public189.py", "--summarize", output, "--contributions")
    if code or report["drafts"] != _DRAFTS or not report["rows"] or not report["contributions"]:
        raise ValueError("Неполный отчёт о наблюдениях")
    counts = report["observed_signals_on_drafts"]
    base, full = counts["base"], counts["full"]
    summary = (
        f"На {report['drafts']} архивных сдачах записано {report['rows']} наблюдений. "
        f"Базовый гейт дал сигналы для {base['red']} неуспешных и {base['green']} успешных сдач, "
        f"полный для {full['red']} и {full['green']} соответственно. Группы заданы исходными оценками. "
        "Вклад компонентов вычислен по тем же наблюдениям."
    )
    if report["blocked"]:
        summary += " В калибровке остались ограничения."
    return {
        "status": "failed" if report["blocked"] else "passed", "summary": summary, "details": report,
        "files": {"План": plan, "Наблюдения": observations},
    }


def regrade(directory):
    output = directory / "capture"
    if not (output / "observations.json").is_file():
        return {"status": "pending", "summary": "Официальная переоценка ожидает полного захвата гейта."}
    code, results = _command(
        "public189.py", "--capture", output, "--jobs", _JOBS, "--compare-groups",
    )
    if len(results) != 2:
        raise RuntimeError("Переоценка прервана до получения всех итогов.")
    capture_report, grades = results
    changes = grades["group_changes"]
    if (capture_report["drafts"] != _DRAFTS or grades["drafts"] != _DRAFTS
            or grades["green"] + grades["red"] != _DRAFTS or code != int(bool(changes))):
        raise ValueError("Неполная официальная переоценка")
    return {
        "status": "failed" if changes else "passed",
        "summary": (
            f"Внешние проверки заново выполнены на {grades['drafts']} сдачах. "
            f"Пройдено {grades['passed']} из {grades['total']} проверок. "
            f"Успешных сдач {grades['green']}, неуспешных {grades['red']}. "
            f"Оценки изменились у {len(grades['mismatches'])} сдач, группа или число проверок "
            f"изменились у {len(changes)}."
        ),
        "details": grades,
    }
