import json
import shutil
import socket
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from evals.handcheck import ROOT, Checks, handler


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("heldout", "dev"):
        shutil.copy(ROOT / "cases" / f"{name}.json", tmp_path)
        rows = json.loads((tmp_path / f"{name}.json").read_text("utf-8"))
        (tmp_path / f"{name}.json").write_text(
            json.dumps([r | {"hand_checked": False} for r in rows]), "utf-8"
        )
    return tmp_path


def flag(folder: Path, case_id: str) -> bool:
    name = "heldout" if case_id.startswith("held") else "dev"
    rows = json.loads((folder / f"{name}.json").read_text("utf-8"))
    return next(bool(r["hand_checked"]) for r in rows if r["id"] == case_id)


def test_the_stored_answer_is_hidden_until_the_person_has_chosen(folder: Path) -> None:
    checks = Checks(folder)
    assert len(checks.state()["cases"]) == 16
    assert len({item["situation"] for item in checks.items.values()}) == 16
    assert len(Checks(folder, everything=True).views) == 50
    shown = json.dumps(checks.state())
    assert "expected" not in shown and "situation" not in shown
    assert checks.answer("held-001", "refunded")["expected"]["clause"] == "3.1"


def test_only_agreed_cases_count_as_checked_and_answers_survive_a_restart(folder: Path) -> None:
    before = {r["id"]: r["expected"] for r in Checks(folder).read("heldout")}
    checks = Checks(folder)
    checks.answer("held-001", "refunded")
    checks.answer("held-003", "refunded")  # over the limit, so the stored answer is a person
    checks.answer("held-003", "in_review")  # too late to change: the stored answer was already shown
    assert flag(folder, "held-001") and not flag(folder, "held-003")
    assert not checks.answers["held-003"]["agrees"]
    checks.verdict("held-003", "stored_wrong", "why?")
    assert not flag(folder, "held-003")
    Checks(folder).verdict("held-003", "stored_right", "")
    assert flag(folder, "held-003")
    assert {r["id"]: r["expected"] for r in Checks(folder).read("heldout")} == before


def test_an_october_payment_is_shown_with_the_policy_of_october(folder: Path) -> None:
    views = {v["id"]: v for v in Checks(folder).views}
    assert views["held-009"]["policy"]["version"] == "2026.1" and views["held-009"]["days"] == 54
    assert views["held-002"]["policy"]["version"] == "2026.2"
    with pytest.raises(ValueError):
        Checks(folder).answer("held-001", "anything")


def test_an_idle_browser_connection_does_not_block_saving(folder: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(Checks(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with socket.create_connection(("127.0.0.1", server.server_port)):
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/answer",
                json.dumps({"id": "held-001", "choice": "refunded"}).encode(),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5) as reply:
                assert json.load(reply)["agrees"]
    finally:
        server.shutdown()
    assert flag(folder, "held-001")
