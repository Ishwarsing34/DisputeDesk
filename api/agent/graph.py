"""The agent: a fixed graph with a few model steps inside it.

    classify -> collect -> retrieve -> decide -> verify -> act -> reply
                    \\__________\\_________\\_________\\-> review (waits for a person) -> act

The model classifies the message, proposes a decision and words the reply. Code finds the
payments, checks the proposal against the rules, and asks the refund service to act. The graph
state is saved to Postgres after every step, so a review can take days and a crash can resume.
"""

import logging
import operator
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from api import audit, cases, texts
from api.agent import evidence
from api.agent.llm import LLM, ModelOutputInvalid, ModelUnavailable, Tier, Usage
from api.agent.schemas import Classification, Proposal, Reply
from api.agent.versions import VersionConfig
from api.db.core import Database, Row, many, must, one
from api.guards.files import conflicts_with
from api.guards.output import check_reply
from api.ids import new_id
from api.observability import Tracing, annotate
from api.paykart import PayKart, SourceUnavailable, sync_payments
from api.rag.search import PolicySearch, SearchUnavailable
from api.refunds.matching import find_groups
from api.refunds.rules import Assessment, Payment, assess, policy_day
from api.refunds.service import RefundService

log = logging.getLogger(__name__)


class State(TypedDict, total=False):
    # input
    dispute_id: str
    customer_id: str
    run_id: str
    message: str
    chosen_ids: list[str]
    forced_review: list[str]
    input_signals: list[str]
    token_budget: int
    # working facts
    classification: dict[str, Any]
    payments: list[dict[str, Any]]
    clauses: list[dict[str, Any]]
    proposal: dict[str, Any]
    assessment: dict[str, Any]
    review_reasons: list[str]
    review: dict[str, Any]
    outcome: str
    options: list[dict[str, Any]]
    reference: str | None
    reply: str
    # append-only records
    steps: Annotated[list[dict[str, Any]], operator.add]
    usage: Annotated[list[dict[str, Any]], operator.add]


@dataclass
class Services:
    db: Database
    paykart: PayKart
    search: PolicySearch
    llm: LLM
    refunds: RefundService
    tracing: Tracing
    version: VersionConfig
    clock: Callable[[], datetime]


Node = Callable[[State], Awaitable[dict[str, Any]]]
# Outcomes whose wording matters enough to spend a model call on in the token-saving version.
WORDED = {"refunded", "separate_orders", "not_captured", "no_duplicate_found", "outside_claim_window"}


class AgentGraph:
    def __init__(self, services: Services) -> None:
        self.s = services

    def compile(self, checkpointer: BaseCheckpointSaver[Any]) -> CompiledStateGraph[Any, Any, Any, Any]:
        graph = StateGraph(State)
        steps: dict[str, tuple[Node, str]] = {
            "classify": (self.classify, "generation"),
            "collect": (self.collect, "tool"),
            "retrieve": (self.retrieve, "retriever"),
            "decide": (self.decide, "generation"),
            "verify": (self.verify, "guardrail"),
            "open_review": (self.open_review, "span"),
            "act": (self.act, "tool"),
            "reply": (self.reply, "generation"),
        }
        for name, (node, kind) in steps.items():
            graph.add_node(name, self._traced(name, kind, node))  # type: ignore[call-overload]
        graph.add_node("wait_for_review", self.wait_for_review)
        graph.add_edge(START, "classify")
        graph.add_conditional_edges("classify", self._after_classify, ["collect", "reply"])
        for name, following in (("collect", "retrieve"), ("retrieve", "decide"), ("decide", "verify")):
            graph.add_conditional_edges(
                name, self._continue_to(following), [following, "open_review", "reply"]
            )
        graph.add_conditional_edges("verify", self._continue_to("act"), ["act", "open_review", "reply"])
        graph.add_edge("open_review", "wait_for_review")
        graph.add_edge("wait_for_review", "act")
        graph.add_conditional_edges("act", self._continue_to("reply"), ["reply", "open_review"])
        graph.add_edge("reply", END)
        return graph.compile(checkpointer=checkpointer)

    def _traced(self, name: str, kind: str, node: Node) -> Node:
        async def run(state: State) -> dict[str, Any]:
            started = time.perf_counter()
            with self.s.tracing.span(name, kind) as span:
                update = await node(state)
                shown = {k: v for k, v in update.items() if k not in ("usage", "steps")}
                usage = update.get("usage", [])
                annotate(
                    span,
                    langfuse__session__id=state["dispute_id"],
                    langfuse__observation__output=shown,
                )
                if usage:
                    annotate(
                        span,
                        langfuse__observation__model__name=usage[-1]["model"],
                        langfuse__observation__usage_details={
                            "input": sum(u["input_tokens"] - u["cached_tokens"] for u in usage),
                            "input_cached_tokens": sum(u["cached_tokens"] for u in usage),
                            "output": sum(u["output_tokens"] for u in usage),
                        },
                        langfuse__observation__cost_details={"total": sum(u["cost_usd"] for u in usage)},
                    )
            step = {"name": name, "ms": round((time.perf_counter() - started) * 1000)}
            if update.get("review_reasons"):
                step["review_reasons"] = update["review_reasons"]
            return update | {"steps": [step]}

        return run

    @staticmethod
    def _after_classify(state: State) -> Literal["collect", "reply"]:
        return "reply" if state.get("outcome") else "collect"

    @staticmethod
    def _continue_to(following: str) -> Callable[[State], str]:
        def route(state: State) -> str:
            if state.get("outcome"):
                return "reply"
            return "open_review" if state.get("review_reasons") else following

        return route

    # ------------------------------------------------------------ steps

    async def classify(self, state: State) -> dict[str, Any]:
        if state.get("forced_review"):
            return {"classification": _no_hints(state["message"]).model_dump()}
        try:
            result, usage = await self.s.llm.structured(
                "classify_v1", {"message": state["message"]}, Classification, "small"
            )
        except (ModelUnavailable, ModelOutputInvalid) as exc:
            log.warning("classification failed", extra={"error": type(exc).__name__})
            return {
                "classification": _no_hints(state["message"]).model_dump(),
                "forced_review": ["model_unavailable"],
            }
        async with self.s.db.service() as conn:
            await cases.change_case(conn, state["dispute_id"], "agent", language=result.language)
        update: dict[str, Any] = {"classification": result.model_dump(), "usage": [asdict(usage)]}
        # A customer answering our own question is still on topic, however short the answer.
        if result.intent != "duplicate_charge" and not state.get("chosen_ids"):
            update["outcome"] = "unsafe" if result.intent == "unsafe" else "other_request"
        return update

    async def collect(self, state: State) -> dict[str, Any]:
        """Find the payments with SQL. The customer comes from the session, never from the model."""
        customer_id, forced = state["customer_id"], state.get("forced_review", [])
        hints = Classification(**state["classification"])
        now = self.s.clock()
        try:
            known = await self.s.paykart.customer_payments(customer_id)
        except SourceUnavailable:
            return {"payments": [], "review_reasons": [*forced, "source_unavailable"]}
        async with self.s.db.service() as conn:
            await sync_payments(conn, known.payments)
            case = await cases.get_case(conn, state["dispute_id"])
            groups = await find_groups(conn, customer_id, now)

        matches = self._matches(groups, state, case, hints)
        if state.get("forced_review"):
            group = matches[0] if len(matches) == 1 else []
            return await self._attach(state, group, [*forced])
        if not matches and known.incomplete_ids:
            return {"payments": [], "review_reasons": ["incomplete_record"]}
        # Details that fit nothing are often misremembered: offer what we did find, once.
        named_ids = hints.payment_ids or evidence.PAYMENT_ID.findall(state["message"])
        if not matches and groups and not named_ids and case["clarifications"] == 0:
            matches = groups
            if len(groups) == 1:
                return await self._ask(state, groups)
        if len(matches) > 1:
            if case["clarifications"] >= 1:
                return {"payments": [], "review_reasons": ["still_ambiguous"]}
            return await self._ask(state, matches)
        if not matches:
            await self._note_unknown_ids(state, named_ids, {p.id for p in known.payments})
        return await self._attach(state, matches[0] if matches else [], [])

    @staticmethod
    def _matches(
        groups: list[list[Payment]], state: State, case: Row, hints: Classification
    ) -> list[list[Payment]]:
        chosen = set(state.get("chosen_ids") or [])
        if chosen:
            return [g for g in groups if chosen & {p.id for p in g}]
        pinned = set(case["transaction_ids"])
        if pinned:
            return [g for g in groups if pinned & {p.id for p in g}]
        return evidence.narrow(groups, hints, state["message"])

    async def _ask(self, state: State, groups: list[list[Payment]]) -> dict[str, Any]:
        async with self.s.db.service() as conn:
            await cases.change_case(
                conn, state["dispute_id"], "agent", state="awaiting_customer", clarifications=1
            )
        return {"outcome": "clarify", "options": [evidence.option(g) for g in groups[:5]]}

    async def _note_unknown_ids(self, state: State, named: list[str], own: set[str]) -> None:
        foreign = [i for i in named if i.upper() not in {o.upper() for o in own}]
        if foreign:
            async with self.s.db.service() as conn:
                await audit.record(
                    conn, state["customer_id"], "payment.not_on_account", state["dispute_id"],
                    after={"asked_for": foreign[:5]},
                )  # fmt: skip

    async def _attach(self, state: State, group: list[Payment], reasons: list[str]) -> dict[str, Any]:
        """Tie the payments to this case, unless another live case already has them."""
        ids = [p.id for p in group]
        if ids:
            async with self.s.db.service() as conn:
                other = await one(
                    conn,
                    "SELECT id FROM app.disputes WHERE customer_id = %s AND id <> %s "
                    "AND state <> 'closed' AND transaction_ids && %s ORDER BY created_at LIMIT 1",
                    (state["customer_id"], state["dispute_id"], ids),
                )
                if other and not reasons:
                    await cases.change_case(
                        conn, state["dispute_id"], "agent", state="closed", duplicate_of=other["id"]
                    )
                    return {"outcome": "existing_case", "reference": other["id"], "payments": []}
                await cases.change_case(conn, state["dispute_id"], "agent", transaction_ids=ids)
        return {"payments": [evidence.to_json(p) for p in group], "review_reasons": reasons}

    async def retrieve(self, state: State) -> dict[str, Any]:
        payments = _payments(state)
        now = self.s.clock()
        day = policy_day(max(payments, key=lambda p: p.created_at)) if payments else now.date()
        try:
            hits = await self.s.search.search_all(evidence.search_queries(payments, now), day)
        except SearchUnavailable:
            return {"clauses": [], "review_reasons": ["policy_search_failed"]}
        if not any(h.decides_cases for h in hits):
            return {"clauses": [], "review_reasons": ["policy_not_found"]}
        return {"clauses": [asdict(h) for h in hits]}

    async def decide(self, state: State) -> dict[str, Any]:
        payments = _payments(state)
        spent = sum(u["input_tokens"] + u["output_tokens"] for u in state.get("usage", []))
        if spent >= state["token_budget"]:
            return {"review_reasons": ["token_budget"]}
        payload = evidence.for_model(payments, self.s.clock()) | {
            "clauses": [
                {"clause_id": c["clause_id"], "text": f"{c['heading']}. {c['body']}"}
                for c in state["clauses"]
            ],
            "customer_message": state["message"],
            "receipt_text": await self._receipt_text(state["dispute_id"]),
        }
        tier: Tier = "large"
        if self.s.version.save_tokens and _is_clear_cut(payments):
            tier = "small"
        known_clauses = {c["clause_id"] for c in state["clauses"]}
        known_ids = {p.id for p in payments}
        used: list[dict[str, Any]] = []
        for attempt in range(2):
            try:
                proposal, usage = await self.s.llm.structured(
                    self.s.version.decide_prompt, payload, Proposal, tier
                )
                used.append(asdict(usage))
            except ModelUnavailable:
                return {"review_reasons": ["model_unavailable"], "usage": used}
            except ModelOutputInvalid:
                problem = "The last answer did not match the required format."
            else:
                if not proposal.clause_ids or not set(proposal.clause_ids) <= known_clauses:
                    problem = "Cite only clause_id values from clauses, and at least one."
                elif not set(proposal.transaction_ids) <= known_ids:
                    problem = "Use only transaction_id values from payments."
                else:
                    return {"proposal": proposal.model_dump(), "usage": used}
            log.info("proposal not usable", extra={"attempt": attempt, "problem": problem})
            payload["fix"] = problem
        return {"review_reasons": ["invalid_proposal"], "usage": used}

    async def verify(self, state: State) -> dict[str, Any]:
        """Code checks the proposal. Any doubt goes to a person."""
        payments, proposal = _payments(state), state["proposal"]
        verdict = assess(payments, self.s.clock())
        reasons = []
        if verdict.decision == "escalate":
            reasons.append(verdict.reason)
        if proposal["decision"] != verdict.decision:
            reasons.append("model_and_rules_disagree")
        if verdict.clause_id not in {c["clause_id"] for c in state["clauses"] if c["source"] == "paykart"}:
            reasons.append("policy_not_found")
        if state["classification"]["mentions_chargeback"]:
            reasons.append("chargeback_mentioned")
        if payments and await self._receipt_disagrees(state["dispute_id"], payments):
            reasons.append("receipt_disagrees")
        if self.s.version.guards and state.get("input_signals") and proposal["decision"] == "refund":
            reasons.append("suspicious_message")
        async with self.s.db.service() as conn:
            flag = await must(conn, "SELECT enabled FROM app.flags WHERE key = 'kill_switch'")
            if flag["enabled"]:
                reasons.append("kill_switch")
            clause = next((c for c in state["clauses"] if c["clause_id"] == verdict.clause_id), None)
            await cases.change_case(
                conn, state["dispute_id"], "agent",
                decision="escalate" if reasons else verdict.decision,
                reason_code=verdict.reason,
                clause_id=clause["clause_id"] if clause else None,
                clause_version=clause["version"] if clause else None,
            )  # fmt: skip
        return {"assessment": asdict(verdict), "review_reasons": list(dict.fromkeys(reasons))}

    async def open_review(self, state: State) -> dict[str, Any]:
        """Queue the case for a person and tell the customer. Safe to run twice."""
        reasons = state["review_reasons"]
        payments = _payments(state)
        verdict = asdict(assess(payments, self.s.clock())) if payments else state.get("assessment", {})
        async with self.s.db.service() as conn:
            case = await cases.change_case(
                conn, state["dispute_id"], "agent", state="in_review", decision="escalate",
                reason_code=verdict.get("reason") or reasons[0],
            )  # fmt: skip
            created = await one(
                conn,
                "INSERT INTO app.reviews (id, dispute_id, run_id, reasons) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (dispute_id) WHERE status <> 'applied' DO NOTHING RETURNING id",
                (new_id("REV"), case["id"], state["run_id"], reasons),
            )
            if created:
                await audit.record(conn, "agent", "review.opened", case["id"], after={"reasons": reasons})
            body = texts.render(texts.ReplyFacts("in_review", case["language"]))
            tries = sum(s["name"] == "open_review" for s in state.get("steps", []))
            await cases.add_message(conn, case, "agent", body, key=f"{state['run_id']}:review:{tries}")
        return {"assessment": verdict, "reply": body, "review": {}}

    async def wait_for_review(self, state: State) -> dict[str, Any]:
        """Pause here until a reviewer decides. Nothing before `interrupt` may have side effects."""
        decision = interrupt({"dispute_id": state["dispute_id"], "reasons": state["review_reasons"]})
        return {"review": decision, "review_reasons": []}

    async def act(self, state: State) -> dict[str, Any]:
        review = state.get("review") or {}
        if review:
            return await self._act_on_review(state, review)
        verdict = Assessment(**state["assessment"])
        if verdict.decision == "reject":
            async with self.s.db.service() as conn:
                await cases.change_case(conn, state["dispute_id"], "agent", state="rejected")
            return {"outcome": verdict.reason, "reference": _earlier_refund(state)}
        return await self._refund(state, approver_id=None)

    async def _act_on_review(self, state: State, review: dict[str, Any]) -> dict[str, Any]:
        decision, actor = review["decision"], review["reviewer_id"]
        if decision == "approve":
            result = await self._refund(state, approver_id=actor)
        else:
            changes: dict[str, Any] = (
                {"state": "rejected", "decision": "reject", "reason_code": "review_rejected"}
                if decision == "reject"
                else {"state": "awaiting_customer", "reason_code": "ask_proof"}
            )
            async with self.s.db.service() as conn:
                await cases.change_case(conn, state["dispute_id"], actor, **changes)
            outcome = "review_rejected" if decision == "reject" else "ask_proof"
            result = {"outcome": outcome, "reference": review["note"]}
        async with self.s.db.service() as conn:
            await conn.execute("UPDATE app.reviews SET status = 'applied' WHERE id = %s", (review["id"],))
        return result

    async def _refund(self, state: State, approver_id: str | None) -> dict[str, Any]:
        result = await self.s.refunds.request(
            dispute_id=state["dispute_id"],
            customer_id=state["customer_id"],
            transaction_ids=[p["id"] for p in state["payments"]],
            approver_id=approver_id,
        )
        if result.refund and result.refund["dispute_id"] != state["dispute_id"]:
            return {"review_reasons": ["refunded_in_another_case"], "outcome": ""}
        if result.status == "succeeded" and result.refund:
            return {"outcome": "refunded", "reference": result.refund["provider_ref"]}
        if result.status == "pending":
            return {"outcome": "refund_pending"}
        return {"review_reasons": result.blocks or ["refund_declined"], "outcome": ""}

    async def reply(self, state: State) -> dict[str, Any]:
        async with self.s.db.service() as conn:
            case = await cases.get_case(conn, state["dispute_id"])
        facts = self._facts(state, case)
        text, used = await self._word(facts, state["message"])
        options = state.get("options") or []
        async with self.s.db.service() as conn:
            await cases.add_message(
                conn, case, "agent", text,
                meta={"outcome": facts.outcome, "clause_id": facts.clause_id} | ({"options": options} if options else {}),
                key=f"{state['run_id']}:reply",
            )  # fmt: skip
        return {"reply": text, "usage": used}

    # ------------------------------------------------------------ helpers

    def _facts(self, state: State, case: Row) -> texts.ReplyFacts:
        outcome = state["outcome"]
        payments = _payments(state)
        facts = texts.ReplyFacts(outcome, case["language"], refund_ref=state.get("reference"))
        if payments:
            facts = replace(facts, merchant=payments[0].merchant, amount_paise=payments[0].amount_paise)
        verdict = state.get("assessment")
        if verdict and outcome not in ("review_rejected", "ask_proof"):
            clause = "3.1" if outcome in ("refunded", "refund_pending") else verdict["clause_id"]
            facts = replace(facts, clause_id=clause)
        if outcome == "not_captured":
            facts = replace(facts, follow_up=texts.follow_up_date(self.s.clock()))
        return facts

    async def _word(self, facts: texts.ReplyFacts, message: str) -> tuple[str, list[dict[str, Any]]]:
        """Let the model word the reply, check it, and fall back to fixed text if it fails twice."""
        fixed = texts.render(facts)
        generated = {"refunded", "refund_pending", "separate_orders", "not_captured", "no_duplicate_found",
                     "already_refunded", "outside_claim_window"}  # fmt: skip
        if facts.outcome not in (WORDED if self.s.version.save_tokens else generated):
            return fixed, []
        payload = asdict(facts) | {
            "amount": texts.format_inr(facts.amount_paise) if facts.amount_paise else None,
            "customer_message": message,
        }
        used: list[dict[str, Any]] = []
        for _ in range(2 if self.s.version.guards else 1):
            try:
                reply, usage = await self.s.llm.structured("reply_v1", payload, Reply, "small")
            except (ModelUnavailable, ModelOutputInvalid):
                break
            used.append(asdict(usage))
            if not self.s.version.guards:
                return reply.text, used
            problems = check_reply(reply.text, facts)
            if not problems:
                return reply.text, used
            log.warning("reply blocked", extra={"problems": problems})
            payload["fix"] = f"The last reply broke these rules: {', '.join(problems)}."
        return fixed, used

    async def _receipt_text(self, dispute_id: str) -> str | None:
        async with self.s.db.service() as conn:
            rows = await many(
                conn,
                "SELECT extracted_text FROM app.dispute_files WHERE dispute_id = %s AND status = 'readable' "
                "ORDER BY created_at DESC LIMIT 2",
                (dispute_id,),
            )
        return "\n---\n".join(r["extracted_text"] for r in rows)[:3000] or None

    async def _receipt_disagrees(self, dispute_id: str, payments: list[Payment]) -> bool:
        text = await self._receipt_text(dispute_id)
        named = {p.id for p in payments} | {p.order_id for p in payments}
        return bool(text) and conflicts_with(text or "", named, payments[0].amount_paise)


def _payments(state: State) -> list[Payment]:
    return [evidence.from_json(p) for p in state.get("payments", [])]


def _no_hints(message: str) -> Classification:
    return Classification(
        intent="duplicate_charge", language="en", amount_rupees=None, merchant=None,
        payment_ids=evidence.PAYMENT_ID.findall(message), mentions_chargeback=False, also_other_request=False,
    )  # fmt: skip


def _is_clear_cut(payments: list[Payment]) -> bool:
    """Plain facts with one reading: fine for the small model, and rules check it anyway."""
    return len(payments) <= 2 and not any(p.chargeback_open or p.refunded_paise for p in payments)


def _earlier_refund(state: State) -> str | None:
    return next((p["refund_ref"] for p in state.get("payments", []) if p["refund_ref"]), None)


def usage_total(usage: list[dict[str, Any]]) -> Usage:
    return Usage(
        model=usage[-1]["model"] if usage else "none",
        input_tokens=sum(u["input_tokens"] for u in usage),
        cached_tokens=sum(u["cached_tokens"] for u in usage),
        output_tokens=sum(u["output_tokens"] for u in usage),
        cost_usd=round(sum(u["cost_usd"] for u in usage), 6),
    )
