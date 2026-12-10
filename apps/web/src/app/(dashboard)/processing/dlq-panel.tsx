"use client";

import { RotateCcw } from "lucide-react";
import { useState } from "react";
import { Button, Card, EmptyState, ErrorState, Loading, Mono, Table, Td, Th } from "@/components/ui";
import { send } from "@/lib/api";
import { fmtDateTime, fmtInt } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { DlqMessage } from "@/lib/types";

interface ReplayResult {
  id: string;
  replayed: string[];
  failed: string[];
  not_found: string[];
  note: string;
}

/**
 * Dead-letter inspection and controlled replay. Peeking briefly hides messages from other
 * readers (short visibility timeout); replay re-enqueues to the main queue, where the
 * worker's dedup makes already-processed events no-ops.
 */
export function DlqPanel({ onReplayed }: { onReplayed: () => void }) {
  const { data, error, mutate, isLoading } = useApi<{ items: DlqMessage[]; count: number }>("dlq/messages?limit=50", {
    refreshInterval: 30_000,
  });
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ReplayResult | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const items = data?.items ?? [];
  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const allSelected = items.length > 0 && items.every((m) => selected.has(m.message_id));

  const replay = async (all: boolean) => {
    const count = all ? "up to 100" : String(selected.size);
    if (!window.confirm(`Replay ${count} dead-lettered message(s) to the main queue?`)) return;
    setBusy(true);
    setActionError(null);
    try {
      const body = all ? { all: true, limit: 100 } : { message_ids: [...selected] };
      const r = await send<ReplayResult>("POST", "dlq/replay", body);
      setResult(r);
      setSelected(new Set());
      await mutate();
      onReplayed();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Replay failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title="Dead-letter queue"
      subtitle="Events that failed permanently or exhausted their retries. Inspect the cause, fix it, then replay."
      actions={
        items.length ? (
          <>
            <Button size="sm" disabled={busy || selected.size === 0} onClick={() => replay(false)}>
              <RotateCcw className="size-3.5" aria-hidden /> Replay selected ({selected.size})
            </Button>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => replay(true)}>
              Replay all
            </Button>
          </>
        ) : null
      }
      bodyClassName="p-0 pb-2"
    >
      {result ? (
        <div role="status" className="mx-4 mb-3 rounded-md border border-border bg-surface-2 p-3 text-sm">
          Replayed {fmtInt(result.replayed.length)}, failed {fmtInt(result.failed.length)}, not found{" "}
          {fmtInt(result.not_found.length)}. <span className="text-ink-2">{result.note}</span>
        </div>
      ) : null}
      {actionError ? (
        <p role="alert" className="mx-4 mb-3 text-sm text-critical">
          {actionError}
        </p>
      ) : null}
      {error && !data ? (
        <div className="px-4">
          <ErrorState error={error} retry={() => mutate()} />
        </div>
      ) : isLoading && !data ? (
        <div className="px-4">
          <Loading />
        </div>
      ) : items.length === 0 ? (
        <EmptyState title="The dead-letter queue is empty">Nothing has failed permanently.</EmptyState>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th className="w-8 pl-4">
                <input
                  type="checkbox"
                  aria-label="Select all messages"
                  checked={allSelected}
                  onChange={() => setSelected(allSelected ? new Set() : new Set(items.map((m) => m.message_id)))}
                />
              </Th>
              <Th>Failed</Th>
              <Th>Error</Th>
              <Th>Event</Th>
              <Th align="right">Attempts</Th>
              <Th>Correlation ID</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((m) => (
              <tr key={m.message_id}>
                <Td className="pl-4">
                  <input
                    type="checkbox"
                    aria-label={`Select message ${m.message_id}`}
                    checked={selected.has(m.message_id)}
                    onChange={() => toggle(m.message_id)}
                  />
                </Td>
                <Td className="whitespace-nowrap">{fmtDateTime(m.failed_at ?? (m.sent_at ? new Date(m.sent_at).toISOString() : null))}</Td>
                <Td>
                  <div className="font-medium">{m.error_type}</div>
                  {m.error_message ? <div className="max-w-md truncate text-xs text-ink-2" title={m.error_message}>{m.error_message}</div> : null}
                </Td>
                <Td>
                  {m.event.undecodable ? (
                    <span className="text-ink-2">Undecodable body</span>
                  ) : (
                    <>
                      <div>{m.event.event_type ?? "—"}</div>
                      <Mono className="text-ink-2">{m.event.provider} · {(m.event.external_call_id ?? "").slice(0, 24)}</Mono>
                    </>
                  )}
                </Td>
                <Td align="right">{m.attempts ?? m.receive_count ?? "—"}</Td>
                <Td>
                  <Mono className="text-ink-2">{m.correlation_id ?? "—"}</Mono>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}
