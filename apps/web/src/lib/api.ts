/** Browser-side access to the VoiceOps API through the dashboard's own /api/backend proxy. */

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details?: unknown,
  ) {
    super(message);
  }
}

const BASE = "/api/backend/";

async function parse<T>(res: Response): Promise<T> {
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; details?: unknown } } | null)?.error;
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(
      res.status,
      err?.code ?? "http_error",
      err?.message ?? (typeof detail === "string" ? detail : `Request failed (${res.status})`),
      err?.details ?? detail,
    );
  }
  return data as T;
}

/** SWR fetcher: `path` is relative to /api/v1, e.g. "overview?from=...". */
export async function fetcher<T>(path: string): Promise<T> {
  const res = await fetch(BASE + path, { headers: { Accept: "application/json" }, cache: "no-store" });
  return parse<T>(res);
}

export async function send<T>(method: "POST" | "PUT" | "PATCH", path: string, body: unknown = {}): Promise<T> {
  const res = await fetch(BASE + path, {
    method,
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
  });
  return parse<T>(res);
}

/** Builds "path?k=v" skipping empty values. */
export function withQuery(path: string, params: Record<string, string | number | boolean | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `${path}?${s}` : path;
}
