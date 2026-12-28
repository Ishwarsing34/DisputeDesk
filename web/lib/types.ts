export type Role = "customer" | "reviewer" | "admin";
export type User = { id: string; name: string; role: Role };

export type CaseState =
  | "open" | "awaiting_customer" | "in_review" | "refund_pending" | "refunded" | "rejected" | "closed";

export type Payment = {
  id: string;
  order_id: string;
  root_order_id: string;
  merchant: string;
  amount_paise: number;
  status: "captured" | "pending" | "failed";
  refunded_paise: number;
  refund_ref: string | null;
  chargeback_open: boolean;
  created_at: string;
};

export type Option = {
  transaction_ids: string[];
  merchant: string;
  amount_paise: number;
  count: number;
  paid_at: string;
};

export type Message = {
  id: number;
  author: "customer" | "agent" | "reviewer" | "system";
  body: string;
  meta: { outcome?: string; options?: Option[] };
  created_at: string;
};

export type Clause = {
  clause_id: string;
  version: string;
  heading: string;
  body: string;
  valid_from: string;
  valid_to: string | null;
};

export type CaseSummary = {
  id: string;
  state: CaseState;
  created_at: string;
  updated_at: string;
  merchant: string | null;
  amount_paise: number | null;
  first_message: string | null;
};

export type CaseDetail = {
  case: {
    id: string;
    state: CaseState;
    reason_code: string | null;
    created_at: string;
    updated_at: string;
    duplicate_of: string | null;
    busy: boolean;
  };
  messages: Message[];
  payments: Payment[];
  refund: { state: string; amount_paise: number; provider_ref: string | null; transaction_id: string } | null;
  files: { id: string; filename: string; status: "readable" | "unreadable" }[];
  clause: Clause | null;
};

export type StreamEvent =
  | { type: "progress"; step: string; text: string }
  | { type: "notice"; text: string }
  | { type: "done"; state: CaseState };

export type QueueItem = {
  id: string;
  dispute_id: string;
  reasons: string[];
  created_at: string;
  risk: "normal" | "elevated";
  assigned_to: string | null;
  assigned_name: string | null;
  customer_name: string;
  merchant: string | null;
  amount_paise: number | null;
  payment_count: number;
};

export type ReviewDetail = {
  review: { id: string; status: string; reasons: string[]; created_at: string };
  case: { id: string; state: CaseState; version: number; risk: string; assigned_to: string | null };
  customer: { name: string; phone_masked: string };
  messages: Message[];
  files: { id: string; filename: string; media_type: string; status: string; extracted_text: string }[];
  history: { at: string; actor: string; action: string; after: Record<string, unknown> | null }[];
  payments: Payment[];
  rules: { decision: string; reason: string; clause_id: string | null } | null;
  approve_blocked: string | null;
  proposal: { decision: string; reasoning: string; clause_ids: string[] } | null;
  clauses: Clause[];
  signals: string[];
  run: { agent_version: string; provider: string; model: string; trace_id: string | null };
};

export type AdminStatus = {
  alerts: string[];
  kill_switch: boolean;
  waiting_reviews: number;
  stuck_refunds: number;
  runs: number;
  spend_today: number;
  llm_provider: string;
  agent_version: string;
};

export type Metric = { score: number; sample_size: number };
export type EvalReport = {
  id: string;
  suite: string;
  agent_version: string;
  provider: string;
  model: string;
  repeats: number;
  git_sha: string | null;
  created_at: string;
  metrics: Record<string, Metric>;
};
