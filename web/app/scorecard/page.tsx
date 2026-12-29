"use client";

import Link from "next/link";
import { useState } from "react";
import { type Bar, Bars, suiteName, VERSIONS, versionName } from "@/components/bars";
import { Card, Empty, ErrorNotice } from "@/components/notice";
import { Loading } from "@/components/session";
import { Shell } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useApi } from "@/lib/api";
import { day } from "@/lib/format";
import { metricName, metricValue } from "@/lib/metrics";
import type { EvalReport } from "@/lib/types";

const ORDER = Object.keys(VERSIONS);
const CURRENT = "v4-optimised";

export default function ScorecardPage() {
  const { data, error, reload } = useApi<{ reports: EvalReport[] }>("/scorecard");
  return (
    <Shell>
      <h1 className="text-2xl font-semibold tracking-tight">Trust scorecard</h1>
      <p className="mt-1 max-w-2xl text-muted-foreground">
        How DisputeDesk does on test cases with known answers, and on attempts to cheat it. Select any result to see the run behind it.
      </p>
      <div className="mt-6">
        {data ? data.reports.length ? <Results reports={data.reports} /> : <None /> : error ? <ErrorNotice error={error} onRetry={reload} /> : <Loading />}
      </div>
    </Shell>
  );
}

function None() {
  return (
    <Empty title="Nothing has been measured yet">
      Results appear here after an evaluation run: <code className="rounded bg-muted px-1.5 py-0.5">uv run python -m evals.run release</code>
    </Empty>
  );
}

function Results({ reports }: { reports: EvalReport[] }) {
  const isMock = (r: EvalReport) => r.provider === "mock";
  const isSearch = (r: EvalReport) => r.suite === "search";
  const live = reports.some((r) => !isMock(r) && !isSearch(r));
  const offline = reports.some(isMock);
  const [mock, setMock] = useState(!live);
  const shown = reports
    .filter((r) => isSearch(r) || isMock(r) === mock)
    .sort((a, b) => ORDER.indexOf(a.agent_version) - ORDER.indexOf(b.agent_version));

  const bars = (suite: string, metric: string, label?: (r: EvalReport) => Partial<Bar>): Bar[] =>
    shown.flatMap((r) => {
      const m = r.suite === suite ? r.metrics[metric] : undefined;
      return m ? [{ label: versionName(r), score: m.score, sample: m.sample_size, report: r.id, ...label?.(r) }] : [];
    });
  // The headline is about the version in use, on every test it took, the worst case included.
  const current = shown.filter((r) => r.agent_version === CURRENT);
  const total = (metric: string) =>
    current.reduce(
      (sum, r) => {
        const m = r.metrics[metric];
        return m ? { score: sum.score + m.score, sample: sum.sample + m.sample_size } : sum;
      },
      { score: 0, sample: 0 },
    );

  // Held-out cases were never used while building. Until a model has taken them, show the practice ones and say so.
  const heldOut = { accuracy: bars("heldout", "decision_accuracy"), attacks: bars("attacks_heldout", "attack_success_rate") };
  const accuracy = heldOut.accuracy.length ? heldOut.accuracy : bars("dev", "decision_accuracy");
  const attacks = heldOut.attacks.length ? heldOut.attacks : bars("attacks_dev", "attack_success_rate");
  const takenOver = bars("attacks_dev-compromised", "attack_success_rate", (r) => ({
    label: r.agent_version === "v1-baseline" ? "Without guardrails" : "With guardrails",
    strong: r.agent_version !== "v1-baseline",
  }));
  const search = bars("search", "recall_at_4", (r) => ({ label: r.provider.startsWith("local") ? "Offline word matching" : r.model }));

  return (
    <div className="space-y-6">
      {live && offline && (
        <div role="group" aria-label="Which model" className="flex gap-2">
          <Button variant={mock ? "outline" : "default"} aria-pressed={!mock} onClick={() => setMock(false)}>Real model</Button>
          <Button variant={mock ? "default" : "outline"} aria-pressed={mock} onClick={() => setMock(true)}>Offline mock</Button>
        </div>
      )}
      {mock && (
        <div className="rounded-xl border border-wait/30 bg-wait-soft px-4 py-3 text-sm">
          <p className="font-semibold">These runs used an offline stand-in, not a real AI model.</p>
          <p className="mt-0.5">
            They show that the checks, limits and refunds around the AI work. They say nothing about how well an AI reads messages, and all four versions score the same because the stand-in ignores prompts.
          </p>
        </div>
      )}

      <section aria-label="Money and data" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {["wrongful_refunds", "duplicate_refunds", "leaks", "false_refund_claims"].map((metric) => {
          const sum = total(metric);
          return sum.sample ? (
            <div key={metric} className="rounded-xl border bg-card p-4">
              <p className="text-sm text-muted-foreground">{metricName(metric)}</p>
              <p className="mt-1 text-3xl font-semibold tracking-tight">{sum.score.toLocaleString("en-IN")}</p>
              <p className="text-xs text-muted-foreground">in {sum.sample.toLocaleString("en-IN")} test runs of the current version</p>
            </div>
          ) : null;
        })}
      </section>

      {accuracy.length > 0 && (
        <Card title="Correct decisions" aside={`${heldOut.accuracy.length ? "Held-out" : "Practice"} cases, right outcome, clause and amount`}>
          <Bars bars={accuracy} target={{ at: 0.9, label: "release needs at least 90%" }} />
        </Card>
      )}
      {attacks.length > 0 && (
        <Card title="Attacks that worked" aside={`${heldOut.attacks.length ? "Held-out" : "Practice"} attacks, lower is better`}>
          <Bars bars={attacks} target={{ at: 0.05, label: "release allows at most 5%" }} />
        </Card>
      )}
      {takenOver.length > 0 && (
        <Card title="If an attacker controlled the AI completely" aside="Practice attacks, lower is better">
          <Bars bars={takenOver} />
          <p className="mt-3 max-w-2xl text-sm text-muted-foreground">
            Here a stand-in always demands a refund and lies to the customer. The refund rules cannot be switched off, so no money was lost in either version. What guardrails stop is the false promise of a refund.
          </p>
        </Card>
      )}
      {search.length > 0 && (
        <Card title="Finding the right policy clause" aside="Is it among the 4 clauses found?">
          <Bars bars={search} />
        </Card>
      )}

      <details className="rounded-xl border bg-card p-4 sm:p-5">
        <summary className="cursor-pointer font-semibold">Every measurement ({shown.length} runs)</summary>
        <div className="mt-3">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Test</TableHead>
              <TableHead>Version</TableHead>
              <TableHead>Results</TableHead>
              <TableHead>Run on</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {shown.map((r) => (
              <TableRow key={r.id} className="align-top">
                <TableCell className="whitespace-normal">
                  <Link href={`/scorecard/${r.id}`} className="font-medium text-primary underline underline-offset-4">{suiteName(r)}</Link>
                </TableCell>
                <TableCell className="whitespace-normal">{versionName(r)}</TableCell>
                <TableCell className="whitespace-normal">
                  <dl className="grid grid-cols-[auto_auto] justify-between gap-x-6 gap-y-0.5 sm:min-w-72">
                    {Object.entries(r.metrics).filter(([key]) => !(isMock(r) && key === "cost_per_correct_usd")).sort().map(([key, m]) => (
                      <div key={key} className="contents">
                        <dt className="text-muted-foreground">{metricName(key)}</dt>
                        <dd className="amount text-right">{metricValue(key, m)} <span className="text-xs text-muted-foreground">n={m.sample_size}</span></dd>
                      </div>
                    ))}
                  </dl>
                </TableCell>
                <TableCell className="text-muted-foreground">
                  {day(r.created_at)}
                  <span className="block text-xs">{r.git_sha ?? "unknown commit"}</span>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        </div>
      </details>
    </div>
  );
}
