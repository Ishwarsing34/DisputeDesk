"""Runs the agent for a case: who may start it, what it may spend, and how it recovers."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from api import audit, cases
from api.agent.graph import Services, State, usage_total
from api.audit import correlation_id
from api.db.core import Row, many, must, one
from api.guards.injection import clean, signals
from api.guards.pii import mask
from api.ids import new_id
from api.observability import annotate, trace_id

log = logging.getLogger(__name__)

MAX_MESSAGE = 2_000
STALE_AFTER = timedelta(minutes=3)
APPEAL_WINDOW = timedelta(days=14)
PROGRESS = {
    "classify": "Reading your message",
    "collect": "Checking your payments",
    "retrieve": "Finding the policy that applies",
    "decide": "Working out a decision",
    "verify": "Checking it against the rules",
    "open_review": "Passing it to a reviewer",
    "act": "Carrying out the decision",
    "reply": "Writing the reply",
}
NOTICES = {
    "in_review": "Your message was added. A person is checking this case.",
    "refund_pending": "Your message was added. Your refund is still being confirmed.",
    "refunded": "This case is finished. Open a new case if you need help with another payment.",
    "closed": "This case is closed. Open a new case if you need help with another payment.",
    "final": "A reviewer has already made the final decision on this case.",
    "late_appeal": "The 14 days to appeal this decision have passed.",
    "repeat": "We already have this message.",
}


@dataclass(frozen=True)
class RunLimits:
    max_steps: int
    case_tokens: int
    customer_daily_tokens: int


Event = dict[str, Any]


class CaseBusy(cases.Conflict):
    """Another message on this case is still being worked on."""


class AgentRunner:
    def __init__(
        self,
        services: Services,
        graph: CompiledStateGraph[Any, Any, Any, Any],
        limits: RunLimits,
        version_name: str,
        clock: Callable[[], datetime],
    ) -> None:
        self._s, self._graph, self._limits = services, graph, limits
        self._version_name, self._clock = version_name, clock
        self._tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------ customer messages

    async def handle_message(
        self,
        customer_id: str,
        dispute_id: str,
        text: str,
        *,
        client_message_id: str,
        chosen_ids: list[str] | None = None,
    ) -> AsyncIterator[Event]:
        """Store the message and start any work. Work continues even if the reader goes away."""
        text = clean(text)
        found = signals(text) if self._s.version.guards else []
        safe = mask(text)
        async with self._s.db.customer(customer_id) as conn:
            await cases.get_case(conn, dispute_id)  # ownership check, through row level security
        async with self._s.db.service() as conn:
            case = await must(conn, "SELECT * FROM app.disputes WHERE id = %s FOR UPDATE", (dispute_id,))
            if case["active_run_id"] and case["active_run_at"] > _now() - STALE_AFTER:
                raise CaseBusy("Still working on your last message. Please wait a moment.")
            last = await one(
                conn,
                "SELECT body, author FROM app.messages WHERE dispute_id = %s AND author = 'customer' "
                "ORDER BY id DESC LIMIT 1",
                (dispute_id,),
            )
            stored = await cases.add_message(
                conn, case, "customer", safe, key=client_message_id,
                meta={"chosen_ids": chosen_ids} if chosen_ids else None,
            )  # fmt: skip
            repeat = stored is None or (
                last is not None and last["body"] == safe and not chosen_ids and case["state"] != "open"
            )
            forced, notice = self._route(case, repeat)
            if notice:
                return self._notice(case, notice)
            if found:
                await cases.change_case(conn, dispute_id, "input-guard", risk="elevated")
                await audit.record(
                    conn, "input-guard", "message.flagged", dispute_id, after={"signals": found}
                )
            if not forced:
                forced = await self._over_budget(conn, case)
            if case["state"] == "awaiting_customer":
                await cases.change_case(conn, dispute_id, customer_id, state="open")
            run_id = await self._claim(conn, case)
        state: State = {
            "dispute_id": dispute_id,
            "customer_id": customer_id,
            "run_id": run_id,
            "message": safe,
            "chosen_ids": chosen_ids or [],
            "forced_review": forced,
            "input_signals": found,
            "token_budget": self._limits.case_tokens,
            "steps": [],
            "usage": [],
        }
        return self._stream(state, run_id, dispute_id)

    def _route(self, case: Row, repeat: bool) -> tuple[list[str], str | None]:
        """Decide from the case state: run the agent, go straight to a person, or just note it."""
        state = case["state"]
        if repeat:
            return [], "repeat"
        if state in ("in_review", "refund_pending", "refunded", "closed"):
            return [], state
        if state == "rejected":
            if case["reason_code"] == "review_rejected":
                return [], "final"
            if _now() - case["updated_at"] > APPEAL_WINDOW:
                return [], "late_appeal"
            return ["appeal"], None
        if state == "awaiting_customer" and case["reason_code"] == "ask_proof":
            return ["proof_received"], None
        return [], None

    async def _over_budget(self, conn: Any, case: Row) -> list[str]:
        used = await must(
            conn,
            "SELECT coalesce(sum(input_tokens + output_tokens) FILTER (WHERE dispute_id = %s), 0) AS on_case, "
            "coalesce(sum(input_tokens + output_tokens) FILTER (WHERE started_at > now() - interval '1 day'), 0) "
            "AS today FROM app.agent_runs WHERE customer_id = %s",
            (case["id"], case["customer_id"]),
        )
        over = (
            used["on_case"] >= self._limits.case_tokens or used["today"] >= self._limits.customer_daily_tokens
        )
        return ["token_budget"] if over else []

    async def _claim(self, conn: Any, case: Row) -> str:
        run_id = new_id("RUN")
        await conn.execute(
            "INSERT INTO app.agent_runs (id, dispute_id, customer_id, agent_version, prompt_version, "
            "provider, model) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (run_id, case["id"], case["customer_id"], self._version_name,
             self._s.version.prompt_version, self._s.llm.provider, self._s.llm.large),
        )  # fmt: skip
        await conn.execute(
            "UPDATE app.disputes SET active_run_id = %s, active_run_at = now() WHERE id = %s",
            (run_id, case["id"]),
        )
        return run_id

    async def _notice(self, case: Row, name: str) -> AsyncIterator[Event]:
        yield {"type": "notice", "text": NOTICES[name]}
        yield {"type": "done", "state": case["state"]}

    # ------------------------------------------------------------ system and reviewer entry points

    async def escalate(self, dispute_id: str, reasons: list[str]) -> None:
        """Send a case to a person without asking the model anything."""
        async with self._s.db.service() as conn:
            case = await must(conn, "SELECT * FROM app.disputes WHERE id = %s FOR UPDATE", (dispute_id,))
            if case["state"] not in ("open", "awaiting_customer", "refund_pending"):
                return
            if case["state"] == "refund_pending":
                refund = await one(
                    conn, "SELECT state FROM app.refunds WHERE group_id = %s", (case["group_id"],)
                )
                if refund is None or refund["state"] != "failed":
                    return  # the reconciler owns refunds that have not settled yet
            run_id = await self._claim(conn, case)
        state: State = {
            "dispute_id": dispute_id, "customer_id": case["customer_id"], "run_id": run_id, "message": "",
            "chosen_ids": [], "forced_review": reasons, "input_signals": [], "token_budget": 0,
            "steps": [], "usage": [],
        }  # fmt: skip
        async for _ in self._stream(state, run_id, dispute_id):
            pass

    async def resume_review(self, review: Row) -> None:
        """Continue the paused graph with a decision that is already saved."""
        run_id = review["run_id"]
        async with self._s.db.service() as conn:
            await conn.execute(
                "UPDATE app.disputes SET active_run_id = %s, active_run_at = now() WHERE id = %s",
                (run_id, review["dispute_id"]),
            )
        decision = {k: review[k] for k in ("id", "decision", "note", "reviewer_id")}
        async for _ in self._stream(Command(resume=decision), run_id, review["dispute_id"]):
            pass

    async def recover(self) -> int:
        """Pick up work that a crash left behind. Run on a schedule by the worker."""
        async with self._s.db.service() as conn:
            stale = await many(
                conn,
                "SELECT r.* FROM app.agent_runs r JOIN app.disputes d ON d.active_run_id = r.id "
                "WHERE d.active_run_at < now() - %s LIMIT 20",
                (STALE_AFTER,),
            )
            unapplied = await many(
                conn,
                "SELECT v.* FROM app.reviews v JOIN app.disputes d ON d.id = v.dispute_id "
                "WHERE v.status = 'decided' AND v.decided_at < now() - interval '30 seconds' "
                "AND d.active_run_id IS NULL LIMIT 20",
            )
            declined = await many(
                conn,
                "SELECT d.id FROM app.disputes d JOIN app.refunds f ON f.group_id = d.group_id "
                "WHERE d.state = 'refund_pending' AND f.state = 'failed' AND d.active_run_id IS NULL LIMIT 20",
            )
        for run in stale:
            log.warning("resuming a stalled run", extra={"run_id": run["id"]})
            snapshot = await self._graph.aget_state(_config(run["id"], self._limits.max_steps))
            if snapshot.next and not snapshot.interrupts:
                async for _ in self._stream(None, run["id"], run["dispute_id"]):
                    pass
            else:
                await self._finish(run["id"], run["dispute_id"], "failed", error="stalled")
                if not snapshot.interrupts:
                    await self.escalate(run["dispute_id"], ["agent_error"])
        for review in unapplied:
            await self.resume_review(review)
        for case in declined:
            await self.escalate(case["id"], ["refund_declined"])
        return len(stale) + len(unapplied) + len(declined)

    # ------------------------------------------------------------ running the graph

    async def _stream(self, payload: Any, run_id: str, dispute_id: str) -> AsyncIterator[Event]:
        """Run in a separate task so that a closed browser tab cannot stop a refund half way."""
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def work() -> None:
            try:
                await self._run(payload, run_id, dispute_id, queue.put_nowait)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(work())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        while (event := await queue.get()) is not None:
            yield event

    async def drain(self) -> None:
        """Wait for running work during shutdown."""
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=20)

    async def _run(self, payload: Any, run_id: str, dispute_id: str, emit: Callable[[Event], None]) -> None:
        started = time.perf_counter()
        config = _config(run_id, self._limits.max_steps)
        with self._s.tracing.span("dispute", "agent") as span:
            annotate(
                span,
                langfuse__trace__name="dispute",
                langfuse__session__id=dispute_id,
                langfuse__version=self._version_name,
                langfuse__trace__metadata__run_id=run_id,
                langfuse__trace__metadata__prompt_version=self._s.version.prompt_version,
                langfuse__trace__metadata__correlation_id=correlation_id.get(),
                langfuse__observation__input=payload.get("message") if isinstance(payload, dict) else None,
            )
            error: str | None = None
            try:
                emit({"type": "progress", "step": "classify", "text": PROGRESS["classify"]})
                async for update in self._graph.astream(payload, config, stream_mode="updates"):
                    for name in update:
                        following = _next_step(name, update[name])
                        if following:
                            emit({"type": "progress", "step": following, "text": PROGRESS[following]})
            except GraphRecursionError:
                error = "step_limit"
            except Exception as exc:
                log.exception("agent run failed")
                error = type(exc).__name__
            values = (await self._graph.aget_state(config)).values
            waiting = bool(values.get("review_reasons")) and not values.get("outcome")
            status = "failed" if error else "waiting_human" if waiting else "completed"
            elapsed = round((time.perf_counter() - started) * 1000)
            await self._finish(
                run_id,
                dispute_id,
                status,
                values=values,
                error=error,
                latency_ms=elapsed,
                trace=trace_id(span),
            )
            annotate(span, langfuse__observation__output=values.get("reply"),
                     langfuse__trace__metadata__status=status)  # fmt: skip
        if error:
            await self.escalate(dispute_id, [error if error == "step_limit" else "agent_error"])
        async with self._s.db.service() as conn:
            case = await cases.get_case(conn, dispute_id)
        emit({"type": "done", "state": case["state"]})

    async def _finish(
        self,
        run_id: str,
        dispute_id: str,
        status: str,
        *,
        values: dict[str, Any] | None = None,
        error: str | None = None,
        latency_ms: int | None = None,
        trace: str | None = None,
    ) -> None:
        values = values or {}
        total = usage_total(values.get("usage", []))
        detail = {
            k: values.get(k)
            for k in ("steps", "classification", "payments", "clauses", "proposal", "assessment",
                      "review_reasons", "input_signals", "outcome", "usage")
        }  # fmt: skip
        async with self._s.db.service() as conn:
            await conn.execute(
                "UPDATE app.agent_runs SET status = %s, input_tokens = %s, cached_tokens = %s, "
                "output_tokens = %s, cost_usd = %s, latency_ms = coalesce(latency_ms, 0) + coalesce(%s, 0), "
                "trace_id = coalesce(trace_id, %s), detail = %s, error = %s, "
                "finished_at = CASE WHEN %s = 'waiting_human' THEN NULL ELSE now() END WHERE id = %s",
                (status, total.input_tokens, total.cached_tokens, total.output_tokens, total.cost_usd,
                 latency_ms, trace, json.dumps(detail, default=str), error, status, run_id),
            )  # fmt: skip
            await conn.execute(
                "UPDATE app.disputes SET active_run_id = NULL, active_run_at = NULL "
                "WHERE id = %s AND active_run_id = %s",
                (dispute_id, run_id),
            )


def _config(run_id: str, max_steps: int) -> Any:
    # `open_review` and `wait_for_review` count as one step to us and two to LangGraph.
    return {"configurable": {"thread_id": run_id}, "recursion_limit": max_steps + 2}


def _next_step(name: str, update: Any) -> str | None:
    if name in ("__interrupt__", "reply", "wait_for_review", "open_review") or not isinstance(update, dict):
        return None
    if update.get("outcome"):
        return "reply"
    if update.get("review_reasons"):
        return "open_review"
    order = ["classify", "collect", "retrieve", "decide", "verify", "act", "reply"]
    return order[order.index(name) + 1]


def _now() -> datetime:
    return datetime.now(UTC)
