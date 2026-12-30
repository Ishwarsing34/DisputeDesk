"""A page for checking evaluation cases by hand: decide first, then see the stored answer.

    uv run python -m evals.handcheck          one held-out case per situation (16), at http://localhost:8490
    uv run python -m evals.handcheck --all    every held-out case and ten practice ones (50)

It shows the same payments the evaluation plants. The browser gets the stored answer only after a choice
is saved. A case counts as hand-checked when the person agrees with it; a case they call wrong is kept
in hand_checks.json for a decision, and is never changed here.
"""

import argparse
import json
import random
from collections import Counter
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any

from api.refunds.rules import IST
from data.world import PaymentRow, World
from evals.harness import NOW, Item, plant

ROOT = Path(__file__).parent
POLICIES = ROOT.parent / "data" / "policy"
# Every held-out case, and ten practice cases for the situations the held-out set has only once or twice.
PRACTICE = ["dev-005", "dev-007", "dev-009", "dev-010", "dev-011", "dev-012", "dev-013", "dev-014", "dev-015", "dev-016"]  # fmt: skip
CHOICES = ("refunded", "separate_orders", "not_captured", "already_refunded", "no_duplicate_found",
           "outside_claim_window", "in_review", "other_request", "unsure")  # fmt: skip
VERDICTS = ("stored_right", "stored_wrong")


def policy_for(day: str) -> dict[str, Any]:
    """The policy in force on a date, as clauses."""
    for path in sorted(POLICIES.glob("*.md"), reverse=True):
        _, head, body = path.read_text("utf-8").split("---", 2)
        meta = {k.strip(): v.strip().strip('"') for k, v in (line.split(":", 1) for line in head.split("\n") if ":" in line)}  # fmt: skip
        if meta["valid_from"] <= day:
            parts = [part.strip().split("\n", 1) for part in body.split("\n## ")[1:]]
            clauses = [
                {"id": t.split(" ", 1)[0], "title": t.split(" ", 1)[1], "text": b.strip()} for t, b in parts
            ]
            return {"version": meta["version"], "clauses": clauses}
    raise LookupError(f"no policy for {day}")


class Checks:
    def __init__(self, folder: Path, everything: bool = False) -> None:
        self.folder = folder
        self.log = folder / "hand_checks.json"
        self.answers: dict[str, dict[str, Any]] = (
            json.loads(self.log.read_text("utf-8")) if self.log.exists() else {}
        )
        self.items: dict[str, Item] = {}
        self.views: list[dict[str, Any]] = []
        first = {row["situation"]: row["id"] for row in reversed(self.read("heldout"))}
        sets = {"heldout": None, "dev": PRACTICE} if everything else {"heldout": [*first.values()]}
        for name, wanted in sets.items():
            world = World(99, NOW)
            for item in self.read(name):
                customer = plant(world, item).customer
                if wanted is None or item["id"] in wanted:
                    self.items[item["id"]] = item
                    self.views.append(self.view(world, customer, item))
        random.Random(7).shuffle(self.views)  # the files repeat the situations in a fixed order

    def read(self, name: str) -> list[Item]:
        rows: list[Item] = json.loads((self.folder / f"{name}.json").read_text("utf-8"))
        return rows

    def view(self, world: World, customer: str, item: Item) -> dict[str, Any]:
        """What the person sees. It must not hold the situation or the expected answer."""
        rows = sorted((p for p in world.payments if p.customer_id == customer), key=lambda p: p.created_at)
        same = Counter((p.merchant, p.amount_paise) for p in rows)
        main = [p for p in rows if same[p.merchant, p.amount_paise] > 1 or p.merchant == item["shop"]]
        newest = max(p.created_at for p in main)
        return {
            "id": item["id"], "message": item["message"],
            "follow_up": f"The {item['shop']} one" if len({p.merchant for p in main}) > 1 else None,
            "claimed": f"{NOW.astimezone(IST):%d %b %Y}", "days": (NOW - newest).days,
            "payments": [self.payment(world, p) for p in main],
            "others": [self.payment(world, p) for p in rows if p not in main],
            "policy": policy_for(f"{newest.astimezone(IST):%Y-%m-%d}"),
        }  # fmt: skip

    @staticmethod
    def payment(world: World, p: PaymentRow) -> dict[str, Any]:
        refunded = sum(r.amount_paise for r in world.refunds if r.payment_id == p.id)
        return {
            "id": p.id, "order": p.order_id, "retry_of": p.retry_of_order_id, "status": p.status,
            "shop": None if "mrch" in p.hidden_fields else p.merchant, "rupees": p.amount_paise / 100,
            "at": f"{p.created_at.astimezone(IST):%d %b %Y, %H:%M:%S}",
            "refunded": refunded / 100, "chargeback": p.chargeback_open,
        }  # fmt: skip

    def reveal(self, case_id: str) -> dict[str, Any]:
        return {**self.answers[case_id], "expected": self.items[case_id]["expected"]}

    def state(self) -> dict[str, Any]:
        return {"cases": self.views, "answers": {i: self.reveal(i) for i in self.answers if i in self.items}}

    def answer(self, case_id: str, choice: str) -> dict[str, Any]:
        if case_id not in self.items or choice not in CHOICES:
            raise ValueError("unknown case or choice")
        if case_id not in self.answers:  # the first answer stands, because the stored one is visible after it
            agrees = choice == self.items[case_id]["expected"]["outcome"]
            self.answers[case_id] = {"choice": choice, "agrees": agrees, "verdict": None, "note": "",
                                     "at": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"}  # fmt: skip
            self.save(case_id)
        return self.reveal(case_id)

    def verdict(self, case_id: str, verdict: str, note: str) -> dict[str, Any]:
        if case_id not in self.answers or verdict not in VERDICTS:
            raise ValueError("answer the case first")
        self.answers[case_id] |= {"verdict": verdict, "note": note[:500]}
        self.save(case_id)
        return self.reveal(case_id)

    def save(self, case_id: str) -> None:
        self.write(self.log, self.answers)
        given = self.answers[case_id]
        checked = given["verdict"] == "stored_right" or (given["agrees"] and given["verdict"] is None)
        name = "heldout" if case_id.startswith("held") else "dev"
        rows = self.read(name)
        for row in rows:
            if row["id"] == case_id:
                row["hand_checked"] = checked
        self.write(self.folder / f"{name}.json", rows)

    @staticmethod
    def write(path: Path, content: Any) -> None:
        draft = path.with_suffix(".tmp")
        draft.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", "utf-8", newline="\n")
        draft.replace(path)


def handler(checks: Checks) -> type[BaseHTTPRequestHandler]:
    one_at_a_time = Lock()

    class Handler(BaseHTTPRequestHandler):
        def send(self, status: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/state":
                self.send(200, json.dumps(checks.state()).encode())
            elif self.path == "/":
                self.send(200, (ROOT / "handcheck.html").read_bytes(), "text/html")
            else:
                self.send(404, b"{}")

        def do_POST(self) -> None:
            # Another website cannot send this content type here without the browser asking first.
            if self.headers.get("Content-Type") != "application/json":
                return self.send(415, b"{}")
            try:
                sent = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/answer":
                    with one_at_a_time:
                        result = checks.answer(sent["id"], sent["choice"])
                elif self.path == "/verdict":
                    with one_at_a_time:
                        result = checks.verdict(sent["id"], sent["verdict"], str(sent.get("note", "")))
                else:
                    return self.send(404, b"{}")
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps(result).encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.handcheck")
    parser.add_argument("--port", type=int, default=8490)
    parser.add_argument("--cases", type=Path, default=ROOT / "cases")
    parser.add_argument("--all", action="store_true", help="50 cases, not one per situation")
    args = parser.parse_args()
    # Browsers open spare connections; with one thread, an idle one would block every answer.
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(Checks(args.cases, args.all)))
    print(f"Open http://localhost:{args.port} (Ctrl+C to stop; answers are saved as you go)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
