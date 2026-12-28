"""Local archive checks and an offline public gate replay for the full benchmark."""

import fcntl
from functools import partial
import hashlib
import os
from pathlib import Path
import stat
import subprocess

from . import diagnostics_archives as archives
from . import diagnostics_behavior as behavior
from . import diagnostics_replay as replay
from .artifacts import digest, read_json, write_json


def _checks(directory):
    return {
        "practice": ("Короткие задания по правилам", archives.practice_sets),
        "pairs": ("Пары примеров и сохранённые голоса", archives.example_pairs),
        "decisions": ("Выбор решения по правилам", archives.decisions),
        "repairs": ("Исправления без подсказок", archives.repairs),
        "rubric": ("Калибровка, перенос и архитектура", archives.rubric),
        "review": ("Сохранённые замечания ревью", archives.review),
        "review-tasks": ("Состав заданий на ревью", archives.review_tasks),
        "rules": ("Go · примеры из правил", behavior.rules),
        "lime": ("Go · lime", partial(behavior.answers, "lime")),
        "cobalt": ("C++ · cobalt", partial(behavior.answers, "cobalt")),
        "amber": ("Go · amber", partial(behavior.answers, "amber")),
        "gate": ("SCB · публичный гейт на 189 сдачах", partial(replay.capture, directory / "replay")),
        "official": ("SCB · официальная переоценка 189 сдач", partial(replay.regrade, directory / "replay")),
    }


def pending() -> dict:
    """Return all expected checks before any local work has started."""
    return {title: {"status": "pending", "summary": "Ожидает запуска.", "artifacts": {}}
            for title, _ in _checks(Path()).values()}


def run(output: Path) -> dict:
    """Run unfinished checks in output/diagnostics and return report rows.

    The private output belongs to a single benchmark run. Completed checks are
    verified on reuse. Missing tools or an interrupted replay leave pending rows
    that can resume without repeating an already collected matrix.
    """
    directory = output.resolve() / "diagnostics"
    if directory.is_relative_to(archives.ROOT) or directory.is_symlink():
        raise ValueError("Для диагностики нужен приватный каталог вне репозитория")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Каталог диагностики должен быть приватным")
    with (directory / ".run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return {title: _check(directory, key, check) for key, (title, check) in _checks(directory).items()}


def _check(directory, key, check):
    path = directory / f"{key}.json"
    if path.is_symlink():
        raise ValueError(f"Недопустимая ссылка на отчёт {key}")
    if path.exists():
        saved = read_json(path)
        report = saved["report"]
        if saved["sha256"] != digest(report):
            raise ValueError(f"Изменилась сохранённая диагностика {key}")
        for item in report["files"].values():
            file = directory / item["path"]
            if not file.is_relative_to(directory) or _hash(file) != item["sha256"]:
                raise ValueError(f"Изменились материалы диагностики {key}")
    else:
        try:
            result = check()
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            return {"status": "pending", "summary": f"Нужен повтор проверки. {error}",
                    "artifacts": {}}
        except (ValueError, KeyError) as error:
            result = {"status": "failed", "summary": "Нарушена целостность входов или результатов.",
                      "details": {"error": str(error)}}
        if result.get("status") == "pending":
            return {**result, "artifacts": {}}
        files = {label: {"path": file.relative_to(directory).as_posix(), "sha256": _hash(file)}
                 for label, file in result.get("files", {}).items()}
        report = {"status": result.get("status", "passed"), "summary": result["summary"],
                  "details": result["details"], "files": files}
        write_json(path, {"report": report, "sha256": digest(report)})
    links = {"Подробности": f"diagnostics/{path.name}"}
    links.update({name: f"diagnostics/{item['path']}" for name, item in report["files"].items()})
    return {"status": report["status"], "summary": report["summary"], "artifacts": links}


def _hash(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("Нет обычного файла диагностики")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
