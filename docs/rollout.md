# Rollout

Each step needs its exit condition met on real traffic. The kill switch works at every step.

| Step | What the agent may do | Move on when |
|---|---|---|
| 1. Shadow | Proposes; a person decides everything | Proposals match people on at least 90% of 200 cases, no wrongful refund proposed and accepted by the rules |
| 2. Approve all | Drafts; a reviewer approves each refund | Reviewers overturn fewer than 5% for two weeks |
| 3. Small amounts | Automatic refunds up to ₹500 | No wrongful or repeated refund in 500 cases |
| 4. Target | Automatic refunds up to ₹2,000, 3 per 30 days | Reviewed monthly |

How to set each step: steps 1 and 2 keep the kill switch on, so nothing is automatic. Steps 3 and 4 turn it off and set
`AUTO_REFUND_LIMIT_PAISE` to `50000`, then `200000`.

A simulated shadow run (`uv run python -m evals.run shadow`) checks that nothing is paid while proposals are still recorded.
With the offline model it proves the mechanism only.

**Go back one step** after any wrongful refund, repeated refund or data leak, or if accuracy drops more than 2 points.
