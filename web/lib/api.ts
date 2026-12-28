"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { StreamEvent } from "./types";

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly reference?: string) {
    super(message);
  }
}

async function failure(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => null);
  const fallback = "DisputeDesk is not answering right now. Try again in a minute.";
  return new ApiError(body?.error?.message ?? fallback, response.status, body?.error?.reference);
}

async function request(path: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch {
    throw new ApiError("You seem to be offline. Check your connection and try again.", 0);
  }
  if (!response.ok) throw await failure(response);
  return response;
}

export async function get<T>(path: string): Promise<T> {
  return (await request(path)).json();
}

export async function post<T>(path: string, body?: unknown): Promise<T> {
  const response = await request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return response.status === 204 ? (undefined as T) : response.json();
}

export async function upload<T>(path: string, file: File): Promise<T> {
  const form = new FormData();
  form.append("file", file);
  return (await request(path, { method: "POST", body: form })).json();
}

/** Sends a message and reports progress until the case has settled. */
export async function stream(path: string, body: unknown, onEvent: (event: StreamEvent) => void) {
  const response = await request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let finished = false;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop() ?? "";
    for (const part of parts) {
      if (!part.startsWith("data: ")) continue;
      const event = JSON.parse(part.slice(6)) as StreamEvent;
      finished ||= event.type === "done";
      onEvent(event);
    }
  }
  // The work carries on without us, so this is a display problem and not a lost message.
  if (!finished) throw new ApiError("The connection dropped. Your message was received; the answer will appear here.", 0);
}

type Loaded<T> = { data?: T; error?: ApiError; reload: () => Promise<void> };

/** Loads a path, and again every so many milliseconds while the tab is visible. The pace may depend on the data. */
export function useApi<T>(path: string | null, pace?: number | ((data: T | undefined) => number)): Loaded<T> {
  const [state, setState] = useState<{ path: string | null; data?: T; error?: ApiError }>({ path });
  const latest = useRef(path);
  useEffect(() => {
    latest.current = path;
  }, [path]);

  const reload = useCallback(async () => {
    if (path === null) return;
    try {
      const data = await get<T>(path);
      if (latest.current === path) setState({ path, data });
    } catch (error) {
      // Keep showing what we had: a failed refresh should not blank the page.
      if (latest.current === path) setState((s) => ({ path, data: s.path === path ? s.data : undefined, error: error as ApiError }));
    }
  }, [path]);

  useEffect(() => void reload(), [reload]);
  const every = typeof pace === "function" ? pace(state.path === path ? state.data : undefined) : pace;
  useEffect(() => {
    if (!every) return;
    const timer = setInterval(() => document.visibilityState === "visible" && void reload(), every);
    return () => clearInterval(timer);
  }, [reload, every]);

  return state.path === path ? { data: state.data, error: state.error, reload } : { reload };
}
