"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";
import { useSession } from "./session";
import { Button } from "./ui/button";

/** Two payments, one of them hollow: the charge that should not be there. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 28 28" aria-hidden className={cn("size-7", className)}>
      <rect x="2" y="4" width="17" height="12" rx="3.5" fill="currentColor" />
      <rect x="9" y="12" width="17" height="12" rx="3.5" fill="var(--background)" stroke="currentColor" strokeWidth="2" strokeDasharray="3.2 2.4" />
    </svg>
  );
}

export function Shell({ children, wide }: { children: React.ReactNode; wide?: boolean }) {
  const { user, signOut } = useSession();
  const path = usePathname();
  const links = [
    user?.role === "customer" && { href: "/cases", label: "My cases" },
    user && user.role !== "customer" && { href: "/review", label: "Review queue" },
    { href: "/scorecard", label: "Trust scorecard" },
  ].filter((link) => !!link);
  const width = wide ? "max-w-7xl" : "max-w-5xl";

  return (
    <div className="flex min-h-dvh flex-col">
      <header className="border-b bg-card">
        <div className={cn("mx-auto flex flex-wrap items-center gap-x-6 gap-y-1 px-4 py-2.5 sm:px-6", width)}>
          <Link href="/" className="flex items-center gap-2 rounded-md font-semibold text-primary outline-offset-4">
            <Mark />
            <span className="text-foreground">DisputeDesk</span>
          </Link>
          <nav aria-label="Main" className="order-last -mx-2 flex w-full gap-1 sm:order-none sm:mx-0 sm:w-auto">
            {links.map(({ href, label }) => {
              const here = path.startsWith(href);
              return (
                <Link
                  key={href}
                  href={href}
                  aria-current={here ? "page" : undefined}
                  className={cn(
                    "rounded-md px-2.5 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground",
                    here && "bg-accent font-medium text-accent-foreground",
                  )}
                >
                  {label}
                </Link>
              );
            })}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm">
            {user ? (
              <>
                <span className="hidden text-muted-foreground sm:inline">{user.name}</span>
                <Button variant="outline" size="sm" onClick={signOut}>
                  Sign out
                </Button>
              </>
            ) : (
              user === null && (
                <Link href="/" className="font-medium text-primary underline-offset-4 hover:underline">
                  Sign in
                </Link>
              )
            )}
          </div>
        </div>
      </header>
      <main id="main" className={cn("mx-auto w-full flex-1 px-4 py-6 sm:px-6 sm:py-8", width)}>
        {children}
      </main>
      <footer className="border-t">
        <p className={cn("mx-auto px-4 py-4 text-xs text-muted-foreground sm:px-6", width)}>
          PayKart is a fictional company. Every customer, payment and refund here is synthetic.
        </p>
      </footer>
    </div>
  );
}
