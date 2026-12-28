"use client";

import { useRouter } from "next/navigation";
import { createContext, use, useCallback, useEffect, useState } from "react";
import { ApiError, get, post } from "@/lib/api";
import type { Role, User } from "@/lib/types";
import { ErrorNotice } from "./notice";
import { Shell } from "./shell";
import { Skeleton } from "./ui/skeleton";

type Session = {
  user: User | null | undefined; // undefined while we do not know yet
  error?: ApiError;
  signedIn: (user: User) => void;
  signOut: () => Promise<void>;
  retry: () => void;
};

const Context = createContext<Session | null>(null);
export const homeFor = (role: Role) => (role === "customer" ? "/cases" : "/review");

export function useSession(): Session {
  const session = use(Context);
  if (!session) throw new Error("useSession needs a SessionProvider");
  return session;
}

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>();
  const [error, setError] = useState<ApiError>();
  const router = useRouter();

  const load = useCallback(() => {
    get<User>("/auth/me")
      .then((found) => {
        setError(undefined);
        setUser(found);
      })
      .catch((problem: ApiError) => (problem.status === 401 ? setUser(null) : setError(problem)));
  }, []);
  useEffect(load, [load]);

  const signOut = async () => {
    await post("/auth/logout").catch(() => undefined);
    setUser(null);
    router.push("/");
  };
  return <Context value={{ user, error, signedIn: setUser, signOut, retry: load }}>{children}</Context>;
}

/** Shows a page only to the right role. The API checks again; this is only about what to display. */
export function Page({ roles, wide, children }: { roles: Role[]; wide?: boolean; children: React.ReactNode }) {
  const { user, error, retry } = useSession();
  const router = useRouter();
  const allowed = user && roles.includes(user.role);
  useEffect(() => {
    if (user === null) router.replace("/");
    else if (user && !allowed) router.replace(homeFor(user.role));
  }, [user, allowed, router]);

  return (
    <Shell wide={wide}>
      {allowed ? (
        children
      ) : error ? (
        <ErrorNotice error={error} onRetry={retry} />
      ) : (
        <Loading />
      )}
    </Shell>
  );
}

export function Loading({ rows = 3 }: { rows?: number }) {
  return (
    <div role="status" className="space-y-3">
      <span className="sr-only">Loading</span>
      <Skeleton className="h-8 w-56" />
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-20 w-full rounded-xl" />
      ))}
    </div>
  );
}
