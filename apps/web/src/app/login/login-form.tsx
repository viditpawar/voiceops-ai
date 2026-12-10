"use client";

import { AudioWaveform } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useState } from "react";
import { Button, Input } from "@/components/ui";

/**
 * Only same-origin paths are accepted as a post-login destination. The value is resolved the
 * way the browser will resolve it (URL parsing strips tabs and newlines, so "/\t/evil.example"
 * becomes "//evil.example"), and rejected unless it stays on this origin.
 */
export function safeNext(next: string | null): string {
  if (!next || !next.startsWith("/")) return "/";
  const base = "http://dashboard.invalid";
  try {
    const url = new URL(next, base);
    if (url.origin !== base) return "/";
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return "/";
  }
}

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        setError(body?.error?.message ?? "Sign-in failed");
        return;
      }
      router.replace(safeNext(params.get("next")));
      router.refresh();
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="w-full max-w-sm rounded-lg border border-border bg-surface p-6">
      <div className="mb-6 flex items-center gap-2 text-ink">
        <AudioWaveform className="size-5 text-accent" aria-hidden />
        <span className="font-semibold tracking-tight">VoiceOps AI</span>
      </div>
      <h1 className="text-lg font-semibold text-ink">Sign in</h1>
      <p className="mt-1 text-sm text-ink-2">Operator access to the reliability dashboard.</p>
      <div className="mt-5 space-y-3">
        <div>
          <label htmlFor="username" className="mb-1 block text-xs text-ink-2">
            Username
          </label>
          <Input id="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} className="w-full" required />
        </div>
        <div>
          <label htmlFor="password" className="mb-1 block text-xs text-ink-2">
            Password
          </label>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="w-full"
            required
          />
        </div>
      </div>
      {error ? (
        <p role="alert" className="mt-3 text-sm text-critical">
          {error}
        </p>
      ) : null}
      <Button type="submit" variant="primary" className="mt-5 w-full" disabled={busy}>
        {busy ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}
