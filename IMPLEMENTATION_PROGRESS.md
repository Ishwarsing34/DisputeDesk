# Implementation progress

Last updated 29 December 2026. Current phase: **9, demo deployed**.

| Phase | Implemented | Verified by |
|---|---|---|
| 1 Foundation | Settings, Docker services, logging, tests | Test suite, real start-up |
| 2 Domain | Schema, roles, row security, rules, refund service, reviews, audit | `test_rules`, `test_refund_service`, `test_api` |
| 3 Policy search | Two policy versions, chunks, hybrid search, citations | `test_rag`, search evaluation (offline embedder) |
| 4 Agent | LangGraph flow, checkpoints, recovery, memory, budgets | `test_agent`, crash tests, evaluation (mock model) |
| 5 Guardrails | Input screen, output check, ownership, limits | `test_guards`, attack sets |
| 6 Web app | Sign-in, cases, chat, review desk, scorecard | 7 browser stories with accessibility and phone-width checks |
| 7 Observability | Correlation IDs, audit log, alerts, OpenTelemetry export | Tests; Langfuse with a stand-in only |
| 8 Evaluation | Case sets, harness, gate, red team, judge code | Offline runs; the gate fails on a sabotaged agent |
| 9 Hardening | Load test, worker recovery, image, CI file, runbooks | Real local processes; GitHub Actions passes; free demo live |

**Failing tests:** none. **Blocked tests:** 3 live-provider tests (`tests/test_live.py`): Gemini passes; Claude and Voyage have no keys.

**Blocked integrations:** Anthropic, Voyage, Langfuse, DeepEval and DeepTeam judges.

**Next:** the list "Remaining work" in [MORNING_HANDOVER.md](MORNING_HANDOVER.md).
