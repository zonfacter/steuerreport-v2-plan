"""Verteilt die regulär gesammelten Backend-Tests auf zwei CI-Gruppen.

Die Läufe 46747187608 (main) und 46742472584 (PR #69) ergeben für die
beiden Gruppen 2.288/2.396 und 2.804/2.714 kumulierte Testsekunden.
Zur Aktualisierung die Zeiten (`testcase/@time`) aus beiden JUnit-Berichten
eines grünen Laufs pro Datei summieren und die Liste neu ausbalancieren.
Danach die Vereinigung der beiden Gruppen mit `--collect-only -q` gegen
die ungeteilte Sammlung prüfen. Neue Dateien landen automatisch in Gruppe 2.
"""

import pytest


SHARD_ONE_FILES = {
    "tests/unit/test_ai_changes.py",
    "tests/unit/test_automatic_price_resolution.py",
    "tests/unit/test_fx_reference_cases.py",
    "tests/unit/test_historical_price_workflow.py",
    "tests/unit/test_history_jobs.py",
    "tests/unit/test_history_source_isolation.py",
    "tests/unit/test_pipeline.py",
    "tests/unit/test_portfolio.py",
    "tests/unit/test_price_admission_acceptance_v2.py",
    "tests/unit/test_price_admission_gates.py",
    "tests/unit/test_price_backfill_checkpoint_acceptance.py",
    "tests/unit/test_reports.py",
    "tests/unit/test_tax_methodology.py",
    "tests/unit/test_tax_wallet_fifo.py",
    "tests/unit/test_tax_years.py",
    "tests/unit/test_workspace_read_models.py",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--backend-shard", choices=("1", "2"), help="Run one CI backend test group")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    shard = config.getoption("--backend-shard")
    if shard is None:
        return

    selected = []
    deselected = []
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        if (path in SHARD_ONE_FILES) == (shard == "1"):
            selected.append(item)
        else:
            deselected.append(item)

    items[:] = selected
    if deselected:
        config.hook.pytest_deselected(items=deselected)


# Ein verlorener Worker kann nach dem letzten Test ohne zugeordneten
# Testfehler enden. In diesem Fall darf die Sitzung nicht grün werden.
_WORKER_LOST = pytest.StashKey[bool]()


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error: object | None) -> None:
    if error is not None:
        node.config.stash[_WORKER_LOST] = True


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    if session.config.stash.get(_WORKER_LOST, False) and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, config: pytest.Config) -> None:
    if config.stash.get(_WORKER_LOST, False):
        terminalreporter.write_sep("!", "Testprozess unerwartet beendet. Diese Gruppe ist nicht bestanden.")
