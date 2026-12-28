import { dayTime } from "@/lib/format";
import type { Message } from "@/lib/types";
import { cn } from "@/lib/utils";

const WHO = { customer: "You", agent: "DisputeDesk", reviewer: "Reviewer", system: "DisputeDesk" };

export function Bubble({ from, at, who, children }: { from: Message["author"]; at?: string; who?: string; children: React.ReactNode }) {
  const mine = from === "customer";
  return (
    <div className={cn("w-fit max-w-[85%] sm:max-w-[75%]", mine && "ml-auto")}>
      <div
        className={cn(
          "rounded-2xl px-3.5 py-2.5 text-[0.9375rem] leading-relaxed break-words whitespace-pre-wrap",
          mine ? "rounded-br-sm bg-primary text-primary-foreground" : "rounded-bl-sm bg-muted",
        )}
      >
        <span className="sr-only">{who ?? WHO[from]}: </span>
        {children}
      </div>
      {at && <p className={cn("mt-1 px-1 text-xs text-muted-foreground", mine && "text-right")}>{who ? `${who}, ` : ""}{dayTime(at)}</p>}
    </div>
  );
}
