import { clock, day, gap, inr } from "@/lib/format";
import type { Payment } from "@/lib/types";
import { cn } from "@/lib/utils";

const COLLECTED = { captured: "Collected", pending: "Pending, not collected", failed: "Failed, not collected" };

/** The payments in question side by side in time, joined by the thing that decides the case: the order. */
export function PaymentPair({ payments }: { payments: Payment[] }) {
  const inOrder = [...payments].sort((a, b) => a.created_at.localeCompare(b.created_at));
  const first = inOrder[0];
  if (!first) return null;
  const orders = new Set(inOrder.map((p) => p.order_id));
  const roots = new Set(inOrder.map((p) => p.root_order_id));
  const link =
    orders.size === 1 ? "Same order number" : roots.size === 1 ? "Second order made by an app retry" : "Different order numbers";
  const joined = roots.size === 1;

  return (
    <div>
      <p className="mb-3">
        <span className="amount text-2xl font-semibold tracking-tight">{inr(first.amount_paise)}</span>{" "}
        <span className="text-muted-foreground">at {first.merchant}, {day(first.created_at)}</span>
      </p>
      <ol className="relative">
        {inOrder.map((payment, index) => {
          const refunded = payment.refunded_paise > 0;
          return (
            <li key={payment.id} className="relative pb-4 pl-7 last:pb-0">
              {index < inOrder.length - 1 && (
                <span
                  aria-hidden
                  className={cn("absolute top-4 bottom-0 left-[5px] border-l-2", joined ? "border-primary" : "border-dashed border-input")}
                />
              )}
              <span
                aria-hidden
                className={cn(
                  "absolute top-1.5 left-0 size-3 rounded-full border-2 border-primary",
                  payment.status === "captured" && !refunded ? "bg-primary" : "bg-card",
                )}
              />
              <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                <span className="amount font-medium">{clock(payment.created_at)}</span>
                <span className="amount text-sm">
                  {refunded ? `${inr(payment.refunded_paise)} refunded` : COLLECTED[payment.status]}
                </span>
              </div>
              <p className="text-xs break-all text-muted-foreground">
                {payment.id} · Order {payment.order_id}
              </p>
              {payment.chargeback_open && <p className="text-xs font-medium text-wait">Bank chargeback open</p>}
              {index > 0 && (
                <p className="text-xs text-muted-foreground">{gap(inOrder[index - 1]!.created_at, payment.created_at)}</p>
              )}
            </li>
          );
        })}
      </ol>
      {inOrder.length > 1 && (
        <p className={cn("mt-3 rounded-md px-2.5 py-1.5 text-sm font-medium", joined ? "bg-accent text-accent-foreground" : "bg-stop-soft text-stop")}>
          {link}
        </p>
      )}
    </div>
  );
}
