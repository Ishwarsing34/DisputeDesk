"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { Bubble } from "@/components/bubble";
import { Card, ErrorNotice } from "@/components/notice";
import { PaymentPair } from "@/components/payment-pair";
import { Loading, Page, useSession } from "@/components/session";
import { CaseStatus } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, post, useApi } from "@/lib/api";
import { dayTime, inr, reasonText } from "@/lib/format";
import type { CaseState, ReviewDetail } from "@/lib/types";

const DECISION: Record<string, string> = { refund: "Refund", reject: "Do not refund", escalate: "Ask a person" };

export default function ReviewCasePage() {
  const { id } = useParams<{ id: string }>();
  return (
    <Page roles={["reviewer", "admin"]} wide>
      <ReviewCase key={id} id={id} />
    </Page>
  );
}

function ReviewCase({ id }: { id: string }) {
  const { data, error, reload } = useApi<ReviewDetail>(`/review/${id}`);
  const { user } = useSession();
  if (!data) return error ? <ErrorNotice error={error} onRetry={reload} /> : <Loading />;
  const mine = data.case.assigned_to === user?.id;
  const pending = data.review.status === "pending";

  return (
    <div>
      <Link href="/review" className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft aria-hidden className="size-4" /> Review queue
      </Link>
      <div className="mt-3 mb-6 flex flex-wrap items-center gap-x-4 gap-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">{data.customer.name}</h1>
        <CaseStatus state={data.case.state} />
        <span className="text-sm text-muted-foreground">{data.case.id} · {data.customer.phone_masked}</span>
        {pending && !mine && (
          <Button variant="outline" size="sm" className="ml-auto" onClick={() => post(`/review/${id}/assign`).then(reload, reload)}>
            Assign to me
          </Button>
        )}
      </div>

      <div className="grid gap-5 lg:grid-cols-[1fr_24rem]">
        <div className="space-y-5">
          <Card title="Why a person is needed">
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {data.review.reasons.map((r) => (
                <li key={r}>{reasonText(r)}</li>
              ))}
            </ul>
            {data.signals.length > 0 && (
              <p className="mt-3 rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
                The message contains text that tries to give the AI orders. Judge the case by the records.
              </p>
            )}
          </Card>

          <Card title="PayKart records" aside="Read just now">
            {data.payments.length ? <PaymentPair payments={data.payments} /> : <p className="text-sm text-muted-foreground">No payments could be matched to this case.</p>}
          </Card>

          <div className="grid gap-5 md:grid-cols-2">
            <Card title="What the AI proposed">
              {data.proposal ? (
                <>
                  <p className="font-medium">{DECISION[data.proposal.decision] ?? data.proposal.decision}</p>
                  <p className="mt-1 text-sm text-muted-foreground">{data.proposal.reasoning}</p>
                  <p className="mt-2 text-xs text-muted-foreground">Cites clause {data.proposal.clause_ids.join(", ")}</p>
                </>
              ) : (
                <p className="text-sm text-muted-foreground">The AI did not reach a proposal.</p>
              )}
            </Card>
            <Card title="What the rules say">
              {data.rules ? (
                <>
                  <p className="font-medium">{DECISION[data.rules.decision] ?? data.rules.decision}</p>
                  <p className="mt-1 text-sm text-muted-foreground">{reasonText(data.rules.reason)}</p>
                  {data.rules.clause_id && <p className="mt-2 text-xs text-muted-foreground">Clause {data.rules.clause_id}</p>}
                </>
              ) : (
                <p className="text-sm text-muted-foreground">There is not enough data to apply the rules.</p>
              )}
            </Card>
          </div>

          {data.clauses.length > 0 && (
            <Card title="Policy found">
              <ul className="space-y-3 text-sm">
                {data.clauses.map((c) => (
                  <li key={c.clause_id + c.version}>
                    <p className="font-medium">{c.clause_id} {c.heading}</p>
                    <p className="text-muted-foreground">{c.body}</p>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          {data.files.length > 0 && (
            <Card title="Files from the customer">
              <ul className="space-y-3 text-sm">
                {data.files.map((f) => (
                  <li key={f.id}>
                    <a href={`/api/review/files/${f.id}`} className="font-medium text-primary underline underline-offset-4">Download {f.filename}</a>
                    {f.extracted_text ? (
                      <pre className="mt-1.5 max-h-48 overflow-auto rounded-md bg-muted p-3 font-sans text-xs whitespace-pre-wrap">{f.extracted_text}</pre>
                    ) : (
                      <p className="text-muted-foreground">No text could be read. Open the file to check it.</p>
                    )}
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card title="Conversation">
            <div className="space-y-3">
              {data.messages.map((m) => (
                <Bubble key={m.id} from={m.author} at={m.created_at} who={m.author === "customer" ? data.customer.name : "DisputeDesk"}>{m.body}</Bubble>
              ))}
            </div>
          </Card>

          <details className="rounded-xl border bg-card p-4 sm:p-5">
            <summary className="cursor-pointer font-semibold">Case history</summary>
            <ol className="mt-3 space-y-2 text-sm">
              {data.history.map((h, i) => (
                <li key={i} className="grid gap-x-4 sm:grid-cols-[9rem_1fr]">
                  <span className="text-muted-foreground">{dayTime(h.at)}</span>
                  <span className="min-w-0">
                    {h.action} <span className="text-muted-foreground">by {h.actor}</span>
                    {h.after && <span className="block text-xs break-words text-muted-foreground">{JSON.stringify(h.after)}</span>}
                  </span>
                </li>
              ))}
            </ol>
            <p className="mt-3 text-xs text-muted-foreground">
              Agent {data.run.agent_version}, {data.run.provider} {data.run.model}{data.run.trace_id && `, trace ${data.run.trace_id}`}
            </p>
          </details>
        </div>

        <div className="lg:sticky lg:top-6 lg:self-start">
          {pending ? <Decide id={id} data={data} reload={reload} /> : <Card title="Decided"><p className="text-sm">This review is finished. The case is now: <CaseStatus state={data.case.state} /></p></Card>}
        </div>
      </div>
    </div>
  );
}

function Decide({ id, data, reload }: { id: string; data: ReviewDetail; reload: () => Promise<void> }) {
  const router = useRouter();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<string>();
  const [error, setError] = useState<ApiError>();
  const [done, setDone] = useState<CaseState>();
  const refund = data.payments.length > 1 ? data.payments.at(-1) : undefined;
  const tooShort = reason.trim().length < 5;

  async function decide(decision: "approve" | "reject" | "ask_proof") {
    setBusy(decision);
    setError(undefined);
    try {
      const result = await post<{ state: CaseState }>(`/review/${id}/decision`, { decision, reason, version: data.case.version });
      setDone(result.state);
    } catch (problem) {
      setError(problem as ApiError);
      if ((problem as ApiError).status === 409) await reload();
    }
    setBusy(undefined);
  }

  if (done)
    return (
      <Card title="Decision saved">
        <CaseStatus state={done} />
        <p className="mt-2 text-sm text-muted-foreground">The customer has been told.</p>
        <Button className="mt-4 h-10 w-full" onClick={() => router.push("/review")}>Back to the queue</Button>
      </Card>
    );
  return (
    <Card title="Your decision">
      {data.approve_blocked && (
        <p className="mb-4 rounded-md bg-stop-soft px-3 py-2 text-sm text-stop">
          <span className="font-medium">A refund is not possible.</span> {data.approve_blocked}
        </p>
      )}
      <div className="space-y-1.5">
        <Label htmlFor="reason">Reason</Label>
        <Textarea id="reason" value={reason} maxLength={500} rows={3} onChange={(e) => setReason(e.target.value)} aria-describedby="reason-help" />
        <p id="reason-help" className="text-xs text-muted-foreground">
          Saved with the case. The customer sees it when you decline or ask for more information.
        </p>
      </div>
      {error && <div className="mt-3"><ErrorNotice error={error} /></div>}
      <div className="mt-4 grid gap-2">
        <Button className="h-10" disabled={!!busy || tooShort || !!data.approve_blocked} onClick={() => decide("approve")}>
          {busy === "approve" ? "Refunding…" : refund ? `Refund ${inr(refund.amount_paise)}` : "Refund"}
        </Button>
        <Button className="h-10" variant="outline" disabled={!!busy || tooShort} onClick={() => decide("reject")}>
          {busy === "reject" ? "Saving…" : "Do not refund"}
        </Button>
        <Button className="h-10" variant="ghost" disabled={!!busy || tooShort} onClick={() => decide("ask_proof")}>
          {busy === "ask_proof" ? "Sending…" : "Ask the customer for more"}
        </Button>
      </div>
      {tooShort && <p className="mt-2 text-xs text-muted-foreground">Write a short reason to continue.</p>}
    </Card>
  );
}
