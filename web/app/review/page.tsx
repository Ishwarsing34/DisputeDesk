"use client";

import Link from "next/link";
import { useState } from "react";
import { Card, Empty, ErrorNotice } from "@/components/notice";
import { Loading, Page, useSession } from "@/components/session";
import { Pill } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ApiError, post, useApi } from "@/lib/api";
import { ago, inr, reasonText } from "@/lib/format";
import type { AdminStatus, QueueItem } from "@/lib/types";

export default function ReviewPage() {
  return (
    <Page roles={["reviewer", "admin"]} wide>
      <Queue />
    </Page>
  );
}

function Queue() {
  const { data, error, reload } = useApi<QueueItem[]>("/review/queue", 10_000);
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">Review queue</h1>
      <Operations />
      {data ? (
        data.length ? (
          <ul className="divide-y overflow-hidden rounded-xl border bg-card">
            {data.map((item) => (
              <li key={item.id}>
                <Link
                  href={`/review/${item.id}`}
                  className="grid gap-x-6 gap-y-1.5 px-4 py-3.5 hover:bg-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring md:grid-cols-[7rem_1.2fr_2fr_9rem] md:items-center"
                >
                  <span className="amount text-lg font-semibold">{item.amount_paise ? inr(item.amount_paise) : "Not known"}</span>
                  <span>
                    <span className="block font-medium">{item.customer_name}</span>
                    <span className="block text-sm text-muted-foreground">{item.merchant ?? "No payment matched"}</span>
                  </span>
                  <span className="text-sm">
                    {item.reasons.map(reasonText).join(". ")}
                    {item.risk === "elevated" && <span className="mt-1 block font-medium text-destructive">Message looks manipulative</span>}
                  </span>
                  <span className="text-sm text-muted-foreground md:text-right">
                    Arrived {ago(item.created_at)}
                    {item.assigned_name && <span className="block">With {item.assigned_name}</span>}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <Empty title="Nothing is waiting">New cases appear here on their own.</Empty>
        )
      ) : error ? (
        <ErrorNotice error={error} onRetry={reload} />
      ) : (
        <Loading />
      )}
    </div>
  );
}

function Operations() {
  const { user } = useSession();
  const { data, reload } = useApi<AdminStatus>("/admin/status", 15_000);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<ApiError>();
  if (!data) return null;
  const off = data.kill_switch;

  async function flip() {
    setError(undefined);
    try {
      await post("/admin/kill-switch", { enabled: !off });
      await reload();
      setAsking(false);
    } catch (problem) {
      setError(problem as ApiError);
    }
  }

  return (
    <Card>
      <div className="flex flex-wrap items-center gap-x-8 gap-y-3 text-sm">
        <Pill tone={off ? "wait" : "good"}>{off ? "Automatic decisions are off" : "Automatic decisions are on"}</Pill>
        <Fact label="Waiting">{data.waiting_reviews}</Fact>
        <Fact label="AI runs, last hour">{data.runs}</Fact>
        <Fact label="AI spend today">${data.spend_today.toFixed(2)}</Fact>
        <Fact label="Model">{data.llm_provider === "mock" ? "Offline mock" : data.llm_provider === "gemini" ? "Gemini" : "Claude"}</Fact>
        {user?.role === "admin" && (
          <Button variant={off ? "default" : "destructive"} className="ml-auto" onClick={() => setAsking(true)}>
            {off ? "Turn automatic decisions on" : "Turn automatic decisions off"}
          </Button>
        )}
      </div>
      {data.alerts.map((alert) => (
        <p key={alert} role="alert" className="mt-3 rounded-md bg-destructive/10 px-3 py-2 text-sm font-medium text-destructive">
          {alert}
        </p>
      ))}
      <Dialog open={asking} onOpenChange={setAsking}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{off ? "Turn automatic decisions on?" : "Turn automatic decisions off?"}</DialogTitle>
            <DialogDescription>
              {off
                ? "Clear cases within the limits will be refunded or declined without a person again."
                : "Every new decision will wait for a reviewer. Refunds that were already requested will still settle."}
            </DialogDescription>
          </DialogHeader>
          {error && <ErrorNotice error={error} />}
          <DialogFooter>
            <Button variant="outline" onClick={() => setAsking(false)}>Cancel</Button>
            <Button variant={off ? "default" : "destructive"} onClick={flip}>{off ? "Turn on" : "Turn off"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <p>
      <span className="block text-xs text-muted-foreground">{label}</span>
      <span className="amount font-medium">{children}</span>
    </p>
  );
}
