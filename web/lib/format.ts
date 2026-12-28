import type { CaseState } from "./types";

const rupees = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 0 });
export const inr = (paise: number) => rupees.format(paise / 100);

const IST = { timeZone: "Asia/Kolkata" } as const;
const dayFormat = new Intl.DateTimeFormat("en-IN", { ...IST, day: "numeric", month: "short", year: "numeric" });
const timeFormat = new Intl.DateTimeFormat("en-IN", { ...IST, hour: "numeric", minute: "2-digit", second: "2-digit" });
const shortFormat = new Intl.DateTimeFormat("en-IN", { ...IST, day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
export const day = (iso: string) => dayFormat.format(new Date(iso));
export const clock = (iso: string) => timeFormat.format(new Date(iso));
export const dayTime = (iso: string) => shortFormat.format(new Date(iso));

export function ago(iso: string): string {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

export function gap(first: string, second: string): string {
  const seconds = Math.abs(new Date(second).getTime() - new Date(first).getTime()) / 1000;
  if (seconds < 120) return `${Math.round(seconds)} seconds later`;
  if (seconds < 7200) return `${Math.round(seconds / 60)} minutes later`;
  return `${Math.round(seconds / 3600)} hours later`;
}

export type Tone = "good" | "wait" | "stop" | "neutral";
export const STATES: Record<CaseState, { label: string; tone: Tone; next: string }> = {
  open: { label: "New", tone: "neutral", next: "Tell us what happened." },
  awaiting_customer: { label: "Needs your answer", tone: "wait", next: "Answer the question in the chat." },
  in_review: { label: "With a reviewer", tone: "wait", next: "A person is checking this. You will see the answer here." },
  refund_pending: { label: "Refund being confirmed", tone: "wait", next: "We asked for your refund and are waiting for confirmation." },
  refunded: { label: "Refunded", tone: "good", next: "The money should reach you in 3 to 5 working days." },
  rejected: { label: "Not refunded", tone: "stop", next: "If you disagree, reply within 14 days and a person will look." },
  closed: { label: "Closed", tone: "stop", next: "Nothing more will happen on this case." },
};

const REASONS: Record<string, string> = {
  over_auto_limit: "Above the automatic refund limit",
  too_many_auto_refunds: "Too many automatic refunds this month",
  appeal: "Customer disagrees with the decision",
  proof_received: "Customer sent more information",
  still_ambiguous: "Unclear which payment is meant",
  model_and_rules_disagree: "The AI and the rules disagree",
  model_unavailable: "The AI was not available",
  invalid_proposal: "The AI gave an unusable answer",
  source_unavailable: "PayKart did not answer",
  incomplete_record: "PayKart record is incomplete",
  policy_not_found: "No policy clause fits",
  policy_search_failed: "Policy search failed",
  chargeback_open: "A bank chargeback is open",
  chargeback_mentioned: "Customer mentioned a bank complaint",
  receipt_disagrees: "The receipt does not match the records",
  suspicious_message: "The message tries to instruct the AI",
  kill_switch: "Automatic decisions are switched off",
  partial_refund: "Part was already refunded",
  linked_orders: "Second order created by an app retry",
  three_or_more: "Three or more payments match",
  token_budget: "AI usage limit reached",
  refund_declined: "PayKart declined the refund",
  refunded_in_another_case: "Already refunded in another case",
  agent_error: "Something went wrong while processing",
  redis_unavailable: "The safety limits could not be checked",
  refund_in_progress: "A refund is already under way",
  payments_not_found: "No matching payments were found",
  another_case_open: "Another case covers these payments",
  database_rule: "The database refused the change",
  step_limit: "Took too many steps",
};
export const reasonText = (code: string) => {
  const words = code.replaceAll("_", " ");
  return REASONS[code] ?? words.charAt(0).toUpperCase() + words.slice(1);
};
