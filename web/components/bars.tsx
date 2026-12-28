import Link from "next/link";
import type { EvalReport } from "@/lib/types";
import { cn } from "@/lib/utils";

export type Bar = { label: string; note?: string; score: number; sample: number; report: string; strong?: boolean };

export const percent = (score: number) => `${(score * 100).toLocaleString("en-IN", { maximumFractionDigits: 1 })}%`;

/** Shares of a whole, one bar per row on a common 0 to 100% scale. Each row opens the run it came from. */
export function Bars({ bars, target }: { bars: Bar[]; target?: { at: number; label: string } }) {
  return (
    <div>
      <ul className="space-y-1">
        {bars.map((bar) => (
          <li key={bar.report + bar.label}>
            <Link
              href={`/scorecard/${bar.report}`}
              className="group grid grid-cols-[1fr_auto] items-center gap-x-3 rounded-md py-1 focus-visible:outline-2 focus-visible:outline-ring sm:grid-cols-[13rem_1fr_9rem]"
            >
              <span className="col-span-2 text-sm sm:col-span-1">
                {bar.label}
                {bar.note && <span className="block text-xs text-muted-foreground">{bar.note}</span>}
              </span>
              <span className="relative block h-5 border-l border-input">
                <span
                  className={cn("absolute inset-y-0 left-0 rounded-r", bar.strong === false ? "bg-input" : "bg-primary", "group-hover:opacity-85")}
                  style={{ width: `${bar.score * 100}%` }}
                />
                {target && <span aria-hidden className="absolute -inset-y-1.5 border-l-[1.5px] border-dashed border-muted-foreground" style={{ left: `${target.at * 100}%` }} />}
              </span>
              <span className="amount text-right text-sm">
                <span className="font-semibold">{percent(bar.score)}</span>
                <span className="text-xs text-muted-foreground"> of {bar.sample.toLocaleString("en-IN")}</span>
              </span>
            </Link>
          </li>
        ))}
      </ul>
      {target && <p className="mt-2 text-xs text-muted-foreground">Dashed line: {target.label}</p>}
    </div>
  );
}

export const VERSIONS: Record<string, string> = {
  "v1-baseline": "First version",
  "v2-prompt": "Stronger prompt",
  "v3-guardrails": "With guardrails",
  "v4-optimised": "Cheaper to run (current)",
  all: "All versions",
};
export const SUITES: Record<string, string> = {
  dev: "Practice cases",
  heldout: "Held-out cases",
  attacks_dev: "Practice attacks",
  attacks_heldout: "Held-out attacks",
  "attacks_dev-compromised": "Practice attacks, AI taken over",
  "attacks_heldout-compromised": "Held-out attacks, AI taken over",
  search: "Policy search",
  shadow: "Shadow run",
  faithfulness: "Reply accuracy, judged by a model",
  deepteam: "DeepTeam attacks",
};
export const versionName = (r: Pick<EvalReport, "agent_version">) => VERSIONS[r.agent_version] ?? r.agent_version;
export const suiteName = (r: Pick<EvalReport, "suite">) => SUITES[r.suite] ?? r.suite;
