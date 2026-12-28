"use client";

import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Card, Empty, ErrorNotice } from "@/components/notice";
import { Loading, Page } from "@/components/session";
import { CaseStatus } from "@/components/status";
import { Button } from "@/components/ui/button";
import { ApiError, post, useApi } from "@/lib/api";
import { DRAFT_KEY } from "@/lib/draft";
import { ago, dayTime, inr } from "@/lib/format";
import type { CaseSummary, Payment } from "@/lib/types";

const PAID = { captured: "", pending: "Pending", failed: "Failed" };

export default function CasesPage() {
  return (
    <Page roles={["customer"]}>
      <Dashboard />
    </Page>
  );
}

function Dashboard() {
  const router = useRouter();
  const cases = useApi<CaseSummary[]>("/disputes", 10_000);
  const payments = useApi<{ payments: Payment[]; total: number }>("/me/payments");
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<ApiError>();
  const [shown, setShown] = useState(8);

  async function start(about?: Payment) {
    setOpening(true);
    setError(undefined);
    try {
      const { id } = await post<{ id: string }>("/disputes");
      if (about) sessionStorage.setItem(DRAFT_KEY + id, `I was charged twice at ${about.merchant} for ${inr(about.amount_paise)}.`);
      router.push(`/cases/${id}`);
    } catch (problem) {
      setError(problem as ApiError);
      setOpening(false);
    }
  }

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-2xl font-semibold tracking-tight">My cases</h1>
        <Button className="h-10 px-4" disabled={opening} onClick={() => start()}>
          {opening ? "Opening…" : "Report a double charge"}
        </Button>
      </div>
      {error && <ErrorNotice error={error} />}

      {cases.data ? (
        cases.data.length ? (
          <ul className="divide-y overflow-hidden rounded-xl border bg-card">
            {cases.data.map((item) => (
              <li key={item.id}>
                <Link href={`/cases/${item.id}`} className="flex items-center gap-4 px-4 py-3.5 hover:bg-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">
                      {item.merchant && item.amount_paise ? `${inr(item.amount_paise)} at ${item.merchant}` : item.first_message}
                    </span>
                    <span className="block text-sm text-muted-foreground">Updated {ago(item.updated_at)}</span>
                  </span>
                  <CaseStatus state={item.state} />
                  <ChevronRight aria-hidden className="size-4 text-muted-foreground" />
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <Empty title="No cases yet">If a payment was taken twice, report it and we will check your records straight away.</Empty>
        )
      ) : cases.error ? (
        <ErrorNotice error={cases.error} onRetry={cases.reload} />
      ) : (
        <Loading rows={2} />
      )}

      <Card title="Recent payments" aside={payments.data && `${payments.data.total} in total`}>
        {payments.data ? (
          <>
            <ul className="divide-y">
              {payments.data.payments.slice(0, shown).map((p) => (
                <li key={p.id} className="flex items-center gap-3 py-2.5 text-sm">
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium">{p.merchant}</span>
                    <span className="block text-xs text-muted-foreground">{dayTime(p.created_at)}</span>
                  </span>
                  <span className="text-right">
                    <span className="amount block font-medium">{inr(p.amount_paise)}</span>
                    <span className="block text-xs text-muted-foreground">
                      {p.refunded_paise ? `${inr(p.refunded_paise)} refunded` : PAID[p.status]}
                    </span>
                  </span>
                  <Button size="sm" variant="ghost" disabled={opening} onClick={() => start(p)} aria-label={`Report ${inr(p.amount_paise)} at ${p.merchant}`}>
                    Report
                  </Button>
                </li>
              ))}
            </ul>
            {shown < payments.data.payments.length && (
              <Button variant="outline" size="sm" className="mt-3" onClick={() => setShown((n) => n + 20)}>
                Show more payments
              </Button>
            )}
          </>
        ) : payments.error ? (
          <ErrorNotice error={payments.error} onRetry={payments.reload} />
        ) : (
          <Loading rows={2} />
        )}
      </Card>
    </div>
  );
}
