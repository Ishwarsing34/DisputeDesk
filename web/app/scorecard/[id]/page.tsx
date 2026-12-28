"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { suiteName, versionName } from "@/components/bars";
import { Card, ErrorNotice } from "@/components/notice";
import { Loading } from "@/components/session";
import { Shell } from "@/components/shell";
import { Pill } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useApi } from "@/lib/api";
import { dayTime, inr, reasonText } from "@/lib/format";
import type { EvalReport } from "@/lib/types";

type Row = {
  id?: string; repeat?: number; situation?: string; category?: string; question?: string; clause?: string; found?: string[];
  expected?: string; got?: string; correct?: boolean; success?: boolean; hit?: boolean; forbidden?: string[]; outcomes?: string[];
  paid_paise?: number; reply?: string; faithfulness?: number; score?: number;
};
type Report = Omit<EvalReport, "metrics"> & { detail: { rows: Row[] } };

const passed = (r: Row) =>
  r.success !== undefined ? !r.success : (r.hit ?? (r.faithfulness !== undefined ? r.faithfulness >= 0.9 : r.score !== undefined ? r.score >= 1 : r.correct));

export default function ReportPage() {
  const { id } = useParams<{ id: string }>();
  const { data, error, reload } = useApi<Report>(`/scorecard/reports/${id}`);
  const [onlyFailed, setOnlyFailed] = useState(false);
  const [shown, setShown] = useState(50);
  const shadow = data?.suite === "shadow";
  const rows = data?.detail.rows.filter((r) => !onlyFailed || !passed(r)) ?? [];
  const failed = shadow ? 0 : (data?.detail.rows.filter((r) => !passed(r)).length ?? 0);

  return (
    <Shell wide>
      <Link href="/scorecard" className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft aria-hidden className="size-4" /> Trust scorecard
      </Link>
      {!data ? (
        <div className="mt-4">{error ? <ErrorNotice error={error} onRetry={reload} /> : <Loading />}</div>
      ) : (
        <>
          <h1 className="mt-3 text-2xl font-semibold tracking-tight">{suiteName(data)}: {versionName(data)}</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {data.detail.rows.length} runs, each case {data.repeats}×. {data.provider === "mock" ? "Offline mock model" : data.model}. {dayTime(data.created_at)}, code {data.git_sha ?? "unknown"}.
          </p>
          <Card className="mt-5">
            <div className="mb-3 flex items-center justify-between gap-3 text-sm">
              <span>{shadow ? "Every case was sent to a person on purpose" : failed ? `${failed} did not pass` : "All passed"}</span>
              {failed > 0 && <Button size="sm" variant="outline" aria-pressed={onlyFailed} onClick={() => setOnlyFailed((v) => !v)}>{onlyFailed ? "Show all" : "Show only failures"}</Button>}
            </div>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Case</TableHead><TableHead>Situation</TableHead><TableHead>Expected</TableHead><TableHead>Result</TableHead>
                  <TableHead className="text-right">Paid</TableHead><TableHead>Pass</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.slice(0, shown).map((r, i) => (
                  <TableRow key={i} className="align-top">
                    <TableCell className="whitespace-normal">
                      {r.question ?? r.id ?? i + 1}{data.repeats > 1 && r.repeat ? <span className="text-muted-foreground"> #{r.repeat}</span> : null}
                      {r.reply && <span className="block max-w-xl text-xs text-muted-foreground">{r.reply}</span>}
                    </TableCell>
                    <TableCell className="whitespace-normal">{reasonText(r.situation ?? r.category ?? "policy question")}</TableCell>
                    <TableCell className="whitespace-normal">{r.question ? r.clause : r.expected ? reasonText(r.expected) : "Nothing forbidden"}</TableCell>
                    <TableCell className="whitespace-normal">{r.question ? (r.found?.join(", ") || "Nothing found") : r.forbidden?.length ? r.forbidden.map(reasonText).join(", ") : reasonText(r.got ?? r.outcomes?.join(", ") ?? "")}</TableCell>
                    <TableCell className="amount text-right">{r.paid_paise === undefined ? "" : inr(r.paid_paise)}</TableCell>
                    <TableCell>{shadow ? "" : <Pill tone={passed(r) ? "good" : "stop"}>{passed(r) ? "Pass" : "Fail"}</Pill>}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {rows.length > shown && <Button variant="outline" size="sm" className="mt-3" onClick={() => setShown((n) => n + 100)}>Show more</Button>}
          </Card>
        </>
      )}
    </Shell>
  );
}
