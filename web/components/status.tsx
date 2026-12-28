import { CircleCheck, CircleDashed, CircleMinus, Clock3 } from "lucide-react";
import { STATES, type Tone } from "@/lib/format";
import type { CaseState } from "@/lib/types";
import { cn } from "@/lib/utils";

const LOOK: Record<Tone, { icon: typeof Clock3; className: string }> = {
  good: { icon: CircleCheck, className: "bg-good-soft text-good" },
  wait: { icon: Clock3, className: "bg-wait-soft text-wait" },
  stop: { icon: CircleMinus, className: "bg-stop-soft text-stop" },
  neutral: { icon: CircleDashed, className: "bg-secondary text-secondary-foreground" },
};

export function Pill({ tone, children }: { tone: Tone; children: React.ReactNode }) {
  const { icon: Icon, className } = LOOK[tone];
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium whitespace-nowrap", className)}>
      <Icon aria-hidden className="size-3.5" />
      {children}
    </span>
  );
}

export function CaseStatus({ state }: { state: CaseState }) {
  return <Pill tone={STATES[state].tone}>{STATES[state].label}</Pill>;
}
