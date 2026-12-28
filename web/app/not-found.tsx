import Link from "next/link";
import { Shell } from "@/components/shell";

export default function NotFound() {
  return (
    <Shell>
      <h1 className="text-2xl font-semibold tracking-tight">This page does not exist</h1>
      <p className="mt-2 text-muted-foreground">
        The link may be old. <Link href="/" className="font-medium text-primary underline underline-offset-4">Go to the start page</Link>
      </p>
    </Shell>
  );
}
