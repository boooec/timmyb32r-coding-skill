"""Use the published bench fixtures with the offline project checker."""

from bench import experiment, verify_examples

from . import catalog, catalog_checks


_TESTS = {
    "rules": ("TestG42ReadingStream", "TestOusterhout23Palette", "TestG34CoverCopy"),
    "lime": ("TestSkateBook",),
    "amber": ("TestWallet",),
}


def _go(image, task, code):
    files = {"go.mod": b"module exercise\n\ngo 1.23\n"}
    if task == "rules":
        fixture = code
    else:
        files["candidate.go"] = code.encode()
        fixture = verify_examples.go_fixture(task, code)
    files["contract_test.go"] = fixture.encode()
    return catalog_checks.go_tests(image, files, ".", _TESTS[task], timeout=30)


def _cpp(image, code):
    files = {"Hike.h": code.encode(), "check.cpp": (verify_examples.HERE / "hike_test.cpp").read_bytes()}
    result = catalog_checks.run(
        image, files, ["sh", "-ec", "c++ -std=c++17 -pedantic-errors check.cpp -o check\nexec ./check"],
        timeout=60,
    )
    return {"passed": result.returncode == 0, "exit": result.returncode,
            "stderr": result.stderr[-4096:].decode("utf-8", errors="replace")}


def rules():
    image = catalog.image({"language": "go"})
    result = _go(image, "rules", verify_examples.go_rules_test())
    return {
        "status": "passed" if result["passed"] else "failed",
        "summary": (
            f"В контейнере прошли {sum(result['cases'].values())} из {len(_TESTS['rules'])} "
            "проверок примеров G42, OUSTERHOUT23 и G34."
        ),
        "details": {"image": image, "tests": result},
    }


def answers(task):
    stage = "transfer" if task == "amber" else "calibration"
    revised = "revised-transfer.md" if task == "amber" else "revised.md"
    sources = {name: f"observed/{name}-{stage}.md" for name in experiment.PROFILES}
    sources["revised"] = f"review/{revised}"
    if task == "cobalt":
        image = catalog_checks.image_id(catalog.slop.resolve_image("dynamic_buffer"))
    else:
        image = catalog.image({"language": "go"})
    results = {}
    for name, path in sources.items():
        code = verify_examples.read_answer(verify_examples.HERE / path)[task]
        results[name] = _cpp(image, code) if task == "cobalt" else _go(image, task, code)
    passed = sum(result["passed"] for result in results.values())
    return {
        "status": "passed" if passed == len(sources) else "failed",
        "summary": (
            f"В отдельных контейнерах прошли {passed} из {len(sources)} сохранённых ответов. "
            "Проверены три исходных варианта и доработка после ревью."
        ),
        "details": {"image": image, "sources": sources, "results": results},
    }
