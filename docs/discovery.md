# Discovery note

PayKart is fictional, so this note records assumptions, not interviews. Replace each one before using this with a real company.

**Problem.** A payment is retried after a timeout and the customer is charged twice. Support reads the message, finds both
payments in a separate system, checks the policy and asks finance to refund. Most of that is lookup work.

**Users.** Customers who want their money and a clear answer. Reviewers who should see only cases that need judgement.
An operations lead who needs to stop automatic decisions quickly.

| Assumption | Why it matters | How to check it |
|---|---|---|
| A true duplicate shares one order number | It is the main rule | Sample 200 past cases with finance |
| ₹2,000 covers most duplicates | Sets how much is automatic | Histogram of past duplicate amounts |
| Customers write in mixed Hinglish | Drives the evaluation set | Read 100 real messages, with consent |
| PayKart accepts an idempotency key | Safe retries depend on it | Provider documentation and a test |
| 3 automatic refunds in 30 days is unusual | Limits abuse | Past refunds per customer |

**In scope:** duplicate charges, chat, receipt upload, automatic small refunds, review queue, scorecard.
**Out of scope:** real payments, fraud, other disputes, voice, fine-tuning, mobile apps, several companies.

**Success:** no wrongful or repeated refund; at least 90% correct decisions on held-out cases; at most 5% of attacks work;
at most 3% of easy cases sent to a person; 95% of answers within 8 seconds.
