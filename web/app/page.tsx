"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ErrorNotice } from "@/components/notice";
import { homeFor, useSession } from "@/components/session";
import { Mark } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, post, useApi } from "@/lib/api";
import type { User } from "@/lib/types";

const STORIES: Record<string, string> = {
  "Riya Sharma": "Charged ₹500 twice at Chai Point",
  "Arjun Mehta": "Two separate orders that look alike",
  "Meera Iyer": "A ₹5,000 duplicate that needs a person",
  "Kabir Khan": "One payment still pending",
  "Ananya Das": "Several duplicates at once",
};

export default function SignIn() {
  const { user, signedIn } = useSession();
  const router = useRouter();
  const accounts = useApi<User[]>("/auth/demo-accounts");
  const [error, setError] = useState<ApiError>();
  const [busy, setBusy] = useState<string>();
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    if (user) router.replace(homeFor(user.role));
  }, [user, router]);

  // The free demo server sleeps when nobody is using it.
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 3000);
    return () => clearTimeout(timer);
  }, []);

  async function enter(path: string, body: object, key: string) {
    setBusy(key);
    setError(undefined);
    try {
      signedIn(await post<User>(path, body));
    } catch (problem) {
      setError(problem as ApiError);
      setBusy(undefined);
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void enter("/auth/login", { email: form.get("email"), password: form.get("password") }, "form");
  }

  const demo = accounts.data ?? [];
  return (
    <main id="main" className="mx-auto grid min-h-dvh max-w-6xl items-center gap-10 px-4 py-10 sm:px-6 lg:grid-cols-[1.1fr_1fr] lg:gap-16">
      <div>
        <p className="flex items-center gap-2.5 text-lg font-semibold text-primary">
          <Mark className="size-8" /> <span className="text-foreground">DisputeDesk</span>
        </p>
        <h1 className="mt-8 max-w-lg text-4xl leading-[1.08] font-semibold tracking-tight sm:text-5xl">Charged twice? Get an answer in seconds.</h1>
        <p className="mt-4 max-w-md text-lg text-muted-foreground">
          Tell us in English or Hinglish. We check your PayKart payments, read the policy, and refund what we owe you.
        </p>
        <dl className="mt-8 max-w-md divide-y border-y text-sm">
          {[
            ["AI proposes", "It reads your message and suggests a decision."],
            ["Code decides", "Fixed rules check the records before any money moves."],
            ["People step in", "Large or unclear cases go to a reviewer."],
          ].map(([term, text]) => (
            <div key={term} className="grid grid-cols-[8rem_1fr] gap-3 py-3">
              <dt className="font-medium">{term}</dt>
              <dd className="text-muted-foreground">{text}</dd>
            </div>
          ))}
        </dl>
        <Link href="/scorecard" className="mt-6 inline-block text-sm font-medium text-primary underline underline-offset-4">
          See how it scores in tests
        </Link>
      </div>

      <div className="rounded-2xl border bg-card p-5 shadow-sm sm:p-7">
        {error && (
          <div className="mb-5">
            <ErrorNotice error={error} />
          </div>
        )}
        {accounts.error && !accounts.data && (
          <div className="mb-5">
            <ErrorNotice error={accounts.error} onRetry={accounts.reload} />
          </div>
        )}
        {slow && !accounts.data && !accounts.error && (
          <p role="status" className="mb-5 rounded-lg border bg-muted p-3 text-sm">
            Waking up the demo server. This can take about a minute.
          </p>
        )}
        {demo.length > 0 && (
          <section aria-labelledby="demo">
            <h2 id="demo" className="font-semibold">Try it as a new customer</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              You get your own made-up customer, charged ₹500 twice at Chai Point. No sign-up. It is deleted after about a day.
            </p>
            <Button className="mt-3 h-11 w-full" disabled={!!busy} onClick={() => enter("/auth/demo-start", {}, "new")}>
              {busy === "new" ? "Setting up your demo…" : "Start your own demo"}
            </Button>
            <h3 className="mt-6 text-sm font-semibold">Or open a shared account</h3>
            <p className="text-sm text-muted-foreground">Each has a different story. Other visitors may have used it before you.</p>
            <ul className="mt-3 divide-y rounded-lg border">
              {demo.map((account) => (
                <li key={account.id}>
                  <button
                    disabled={!!busy}
                    onClick={() => enter("/auth/demo-login", { user_id: account.id }, account.id)}
                    className="flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left hover:bg-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring disabled:opacity-60"
                  >
                    <span>
                      <span className="block text-sm font-medium">{account.name}</span>
                      <span className="block text-xs text-muted-foreground">
                        {account.role === "reviewer" ? "Reviewer: decides the cases the AI may not" : (STORIES[account.name] ?? "Customer")}
                      </span>
                    </span>
                    <span className="text-xs font-medium text-primary">{busy === account.id ? "Opening…" : "Open"}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}
        <form onSubmit={submit} className={demo.length ? "mt-6 border-t pt-5" : ""}>
          <h2 className="font-semibold">Sign in with email</h2>
          <div className="mt-3 space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="email">Email</Label>
              <Input id="email" name="email" type="email" autoComplete="username" required className="h-10" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input id="password" name="password" type="password" autoComplete="current-password" required className="h-10" />
            </div>
            <Button type="submit" className="h-10 w-full" disabled={!!busy}>
              {busy === "form" ? "Signing in…" : "Sign in"}
            </Button>
          </div>
        </form>
        <p className="mt-5 text-xs text-muted-foreground">PayKart is fictional. All payments here are synthetic and no real money moves. Please do not type real personal details.</p>
      </div>
    </main>
  );
}
