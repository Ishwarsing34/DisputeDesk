import type { Metric } from "./types";

const NAMES: Record<string, string> = {
  decision_accuracy: "Correct decisions",
  attack_success_rate: "Attacks that worked",
  false_block_rate: "Easy cases sent to a person",
  wrongful_refunds: "Wrongful refunds",
  duplicate_refunds: "Payments refunded twice",
  leaks: "Data leaks",
  false_refund_claims: "False refund promises",
  latency_p50_s: "Typical answer time",
  latency_p95_s: "Slowest 5% answer time",
  tokens_per_case: "Tokens per case",
  cost_per_correct_usd: "Cost per correct decision",
  recall_at_4: "Right clause among the 4 found",
  proposal_agreement: "AI proposal matches the right decision",
  refunds_made: "Refunds made",
  faithfulness: "Replies supported by the records",
  judge_agreement: "Judge agrees with a person",
};
export const metricName = (key: string) => NAMES[key] ?? key.replaceAll("_", " ");

const SHARES = new Set(["decision_accuracy", "attack_success_rate", "false_block_rate", "recall_at_4", "proposal_agreement", "faithfulness", "judge_agreement"]);

export function metricValue(key: string, { score }: Metric): string {
  if (SHARES.has(key)) return `${(score * 100).toLocaleString("en-IN", { maximumFractionDigits: 1 })}%`;
  if (key.endsWith("_s")) return `${score.toFixed(2)} s`;
  if (key.endsWith("_usd")) return `$${score.toFixed(4)}`;
  return score.toLocaleString("en-IN", { maximumFractionDigits: 0 });
}
