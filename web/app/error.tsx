"use client";

import { ErrorNotice } from "@/components/notice";

export default function ErrorPage({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <main id="main" className="mx-auto max-w-xl px-4 py-20">
      <ErrorNotice error={{ message: "This page could not be shown. Your cases are safe.", reference: error.digest }} onRetry={reset} />
    </main>
  );
}
