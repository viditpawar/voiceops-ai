"use client";

import useSWR, { type SWRConfiguration } from "swr";
import { fetcher } from "./api";
import type { Meta, Session } from "./types";

/** Polls a VoiceOps API path (relative to /api/v1). Pass null to skip. */
export function useApi<T>(path: string | null, opts: SWRConfiguration<T> = {}) {
  return useSWR<T>(path, fetcher, {
    refreshInterval: 15_000,
    keepPreviousData: true,
    revalidateOnFocus: true,
    shouldRetryOnError: (err: unknown) => !(err instanceof Error && "status" in err && (err as { status: number }).status < 500),
    ...opts,
  });
}

export function useMeta() {
  return useApi<Meta>("meta", { refreshInterval: 60_000 });
}

async function sessionFetcher(): Promise<Session> {
  const res = await fetch("/api/session", { cache: "no-store" });
  if (!res.ok) throw new Error("Session check failed");
  return res.json();
}

export function useSession() {
  return useSWR<Session>("session", sessionFetcher, { refreshInterval: 300_000 });
}
