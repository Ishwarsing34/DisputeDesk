"use client";

import { ArrowLeft, Check, LoaderCircle, Paperclip, SendHorizontal } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Bubble } from "@/components/bubble";
import { Card, ErrorNotice } from "@/components/notice";
import { PaymentPair } from "@/components/payment-pair";
import { Loading, Page } from "@/components/session";
import { CaseStatus } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, stream, upload, useApi } from "@/lib/api";
import { DRAFT_KEY } from "@/lib/draft";
import { dayTime, inr, STATES } from "@/lib/format";
import type { CaseDetail, Option } from "@/lib/types";

const MAX_LENGTH = 2000;
const STARTERS = ["I was charged twice for the same order.", "Paisa do baar kat gaya, refund karo."];

export default function CasePage() {
  const { id } = useParams<{ id: string }>();
  return (
    <Page roles={["customer"]} wide>
      <CaseView key={id} id={id} />
    </Page>
  );
}

/** While someone or something else is working on the case, look for news often. */
const pace = (data?: CaseDetail) =>
  data?.case.busy || data?.case.state === "in_review" || data?.case.state === "refund_pending" ? 3_000 : 15_000;

function CaseView({ id }: { id: string }) {
  const { data, error, reload } = useApi<CaseDetail>(`/disputes/${id}`, pace);

  if (!data) return error ? <ErrorNotice error={error} onRetry={error.status === 404 ? undefined : reload} /> : <Loading />;
  const state = STATES[data.case.state];
  return (
    <div>
      <Link href="/cases" className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft aria-hidden className="size-4" /> My cases
      </Link>
      <div className="mt-3 grid gap-6 lg:grid-cols-[1fr_22rem]">
        <Chat id={id} data={data} reload={reload} />
        <aside className="space-y-4 lg:order-none">
          <Card>
            <div aria-live="polite">
              <CaseStatus state={data.case.state} />
              <p className="mt-2 text-sm">{state.next}</p>
            </div>
            {data.refund?.provider_ref && (
              <p className="mt-3 border-t pt-3 text-sm">
                Refund reference
                <span className="amount block font-medium break-all">{data.refund.provider_ref}</span>
              </p>
            )}
            {data.case.duplicate_of && (
              <Link href={`/cases/${data.case.duplicate_of}`} className="mt-3 block text-sm font-medium text-primary underline underline-offset-4">
                Open the existing case
              </Link>
            )}
            <p className="mt-3 text-xs text-muted-foreground">
              {id} · opened {dayTime(data.case.created_at)}
            </p>
          </Card>
          {data.payments.length > 0 && (
            <Card title="What the records show">
              <PaymentPair payments={data.payments} />
            </Card>
          )}
          {data.clause && (
            <Card title="Policy used">
              <p className="text-sm font-medium">
                {data.clause.clause_id} {data.clause.heading}
              </p>
              <p className="mt-1 text-sm text-muted-foreground">{data.clause.body}</p>
              <p className="mt-2 text-xs text-muted-foreground">Version {data.clause.version}, in force on the payment date</p>
            </Card>
          )}
        </aside>
      </div>
    </div>
  );
}

type Sending = { text: string; steps: string[] };

function Chat({ id, data, reload }: { id: string; data: CaseDetail; reload: () => Promise<void> }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState<Sending>();
  const [note, setNote] = useState<string>();
  const [error, setError] = useState<ApiError>();
  const [uploading, setUploading] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const busy = !!sending || data.case.busy;
  const finished = data.case.state === "refunded" || data.case.state === "closed";

  useEffect(() => {
    const draft = sessionStorage.getItem(DRAFT_KEY + id);
    if (!draft) return;
    sessionStorage.removeItem(DRAFT_KEY + id);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the draft exists only in the browser
    setText(draft);
  }, [id]);

  const steps = sending?.steps.length ?? 0;
  useEffect(() => {
    if (data.messages.length || steps) end.current?.scrollIntoView({ block: "nearest" });
  }, [data.messages.length, steps]);

  async function send(message: string, chosen: string[] = []) {
    const body = message.trim();
    if (!body || busy) return;
    setSending({ text: body, steps: [] });
    setText("");
    setNote(undefined);
    setError(undefined);
    let stored = false;
    try {
      await stream(
        `/disputes/${id}/messages`,
        { text: body, client_message_id: crypto.randomUUID(), transaction_ids: chosen },
        (event) => {
          stored = true;
          if (event.type === "progress") setSending((s) => s && { ...s, steps: [...s.steps, event.text] });
          if (event.type === "notice") setNote(event.text);
        },
      );
    } catch (problem) {
      setError(problem as ApiError);
      if (!stored) setText(body); // nothing was saved, so give the words back
    }
    await reload();
    setSending(undefined);
  }

  async function attach(file: File | undefined) {
    if (!file) return;
    setUploading(true);
    setError(undefined);
    try {
      await upload(`/disputes/${id}/files`, file);
      await reload();
    } catch (problem) {
      setError(problem as ApiError);
    }
    setUploading(false);
    if (picker.current) picker.current.value = "";
  }

  const last = data.messages.at(-1);
  const options = !busy && data.case.state === "awaiting_customer" ? last?.meta.options : undefined;
  return (
    <section aria-label="Conversation" className="flex min-h-[28rem] flex-col rounded-xl border bg-card lg:h-[calc(100dvh-13rem)]">
      <div className="flex-1 space-y-4 overflow-y-auto p-4 sm:p-5" aria-live="polite">
        <Bubble from="agent">Hi. Tell me about the double charge: the shop, the amount or the date all help. English or Hinglish is fine.</Bubble>
        {data.messages.length === 0 && !sending && (
          <div className="flex flex-wrap gap-2">
            {STARTERS.map((line) => (
              <Button key={line} variant="outline" className="h-auto rounded-full py-1.5 whitespace-normal" onClick={() => setText(line)}>
                {line}
              </Button>
            ))}
          </div>
        )}
        {data.messages.map((m) => (
          <Bubble key={m.id} from={m.author} at={m.created_at}>
            {m.body}
          </Bubble>
        ))}
        {options && <Choices options={options} onChoose={(o) => send(`The ${o.merchant} payment of ${inr(o.amount_paise)}`, o.transaction_ids)} />}
        {sending && !data.messages.some((m) => m.author === "customer" && m.body === sending.text) && <Bubble from="customer">{sending.text}</Bubble>}
        {busy && <Progress steps={sending?.steps ?? ["Working on your message"]} />}
        {note && <p className="text-center text-sm text-muted-foreground">{note}</p>}
        <div ref={end} />
      </div>

      <div className="border-t p-3 sm:p-4">
        {error && (
          <div className="mb-3">
            <ErrorNotice error={error} />
          </div>
        )}
        {data.files.length > 0 && (
          <ul className="mb-2 flex flex-wrap gap-2 text-xs">
            {data.files.map((f) => (
              <li key={f.id} className="flex items-center gap-1.5 rounded-md bg-muted px-2 py-1">
                <Paperclip aria-hidden className="size-3" />
                {f.filename}
                {f.status === "unreadable" && <span className="text-muted-foreground">(kept for the reviewer)</span>}
              </li>
            ))}
          </ul>
        )}
        {finished ? (
          <p className="text-sm text-muted-foreground">
            This case is finished. For another payment, <Link href="/cases" className="font-medium text-primary underline underline-offset-4">open a new case</Link>.
          </p>
        ) : (
          <form
            className="flex items-end gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void send(text);
            }}
          >
            <input ref={picker} type="file" className="sr-only" tabIndex={-1} aria-hidden accept="application/pdf,image/png,image/jpeg" onChange={(e) => attach(e.target.files?.[0])} />
            <Button type="button" variant="ghost" size="icon" className="size-11" aria-label="Attach a receipt (PDF, PNG or JPEG)" disabled={uploading} onClick={() => picker.current?.click()}>
              {uploading ? <LoaderCircle className="animate-spin" /> : <Paperclip />}
            </Button>
            <Textarea
              aria-label="Your message"
              placeholder={data.case.state === "rejected" ? "Disagree? Tell us why." : "Write a message"}
              value={text}
              maxLength={MAX_LENGTH}
              rows={1}
              className="max-h-40 min-h-11 flex-1 resize-none py-2.5"
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void send(text);
                }
              }}
            />
            <Button type="submit" size="icon" className="size-11" aria-label="Send" disabled={busy || !text.trim()}>
              <SendHorizontal />
            </Button>
          </form>
        )}
      </div>
    </section>
  );
}

function Choices({ options, onChoose }: { options: Option[]; onChoose: (option: Option) => void }) {
  return (
    <div role="group" aria-label="Which payment?" className="grid max-w-xl gap-2 sm:grid-cols-2">
      {options.map((option) => (
        <button
          key={option.transaction_ids.join()}
          onClick={() => onChoose(option)}
          className="rounded-lg border border-input px-3.5 py-2.5 text-left hover:border-primary hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
        >
          <span className="amount block font-semibold">{inr(option.amount_paise)}</span>
          <span className="block text-sm">{option.merchant}</span>
          <span className="block text-xs text-muted-foreground">
            {option.count} payments, {dayTime(option.paid_at)}
          </span>
        </button>
      ))}
    </div>
  );
}

function Progress({ steps }: { steps: string[] }) {
  return (
    <ol className="space-y-1.5 text-sm" data-testid="progress">
      {steps.map((step, index) => {
        const current = index === steps.length - 1;
        return (
          <li key={index} className={current ? "flex items-center gap-2 font-medium" : "flex items-center gap-2 text-muted-foreground"}>
            {current ? <LoaderCircle aria-hidden className="size-4 animate-spin text-primary" /> : <Check aria-hidden className="size-4 text-good" />}
            {step}
          </li>
        );
      })}
    </ol>
  );
}
