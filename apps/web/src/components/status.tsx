import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  CircleSlash,
  Info,
  PhoneOff,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import type { ReactNode } from "react";
import type { IncidentStatus, Outcome, Severity } from "@/lib/types";
import { cx } from "./ui";

/**
 * Status is never color alone: every badge carries an icon and a text label. The status hue
 * colors the icon; the label stays in text ink.
 */

type Tone = "good" | "warning" | "serious" | "critical" | "neutral";

const TONE_BG: Record<Tone, string> = {
  good: "bg-good-bg",
  warning: "bg-warning-bg",
  serious: "bg-serious-bg",
  critical: "bg-critical-bg",
  neutral: "bg-neutral-bg",
};
const TONE_ICON: Record<Tone, string> = {
  good: "text-good",
  warning: "text-warning",
  serious: "text-serious",
  critical: "text-critical",
  neutral: "text-ink-2",
};

export function Badge({ tone, icon, children }: { tone: Tone; icon: ReactNode; children: ReactNode }) {
  return (
    <span
      className={cx(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap text-ink",
        TONE_BG[tone],
      )}
    >
      <span className={cx("inline-flex", TONE_ICON[tone])} aria-hidden>
        {icon}
      </span>
      {children}
    </span>
  );
}

const I = "size-3.5";

export function OutcomeBadge({ outcome }: { outcome: Outcome }) {
  switch (outcome) {
    case "successful":
      return <Badge tone="good" icon={<CheckCircle2 className={I} />}>Successful</Badge>;
    case "unsuccessful":
      return <Badge tone="warning" icon={<AlertTriangle className={I} />}>Unsuccessful</Badge>;
    case "failed":
      return <Badge tone="critical" icon={<XCircle className={I} />}>Failed</Badge>;
    case "not_connected":
      return <Badge tone="neutral" icon={<PhoneOff className={I} />}>Not connected</Badge>;
    default:
      return <Badge tone="neutral" icon={<CircleDashed className={I} />}>In progress</Badge>;
  }
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  switch (severity) {
    case "critical":
      return <Badge tone="critical" icon={<AlertOctagon className={I} />}>Critical</Badge>;
    case "high":
      return <Badge tone="serious" icon={<ShieldAlert className={I} />}>High</Badge>;
    case "medium":
      return <Badge tone="warning" icon={<AlertTriangle className={I} />}>Medium</Badge>;
    default:
      return <Badge tone="neutral" icon={<Info className={I} />}>Low</Badge>;
  }
}

export function IncidentStatusBadge({ status }: { status: IncidentStatus }) {
  switch (status) {
    case "open":
      return <Badge tone="critical" icon={<AlertOctagon className={I} />}>Open</Badge>;
    case "acknowledged":
      return <Badge tone="warning" icon={<CircleDashed className={I} />}>Acknowledged</Badge>;
    default:
      return <Badge tone="good" icon={<CheckCircle2 className={I} />}>Resolved</Badge>;
  }
}

export function HealthBadge({ ok, okLabel = "Healthy", badLabel = "Unhealthy" }: { ok: boolean; okLabel?: string; badLabel?: string }) {
  return ok ? (
    <Badge tone="good" icon={<CheckCircle2 className={I} />}>{okLabel}</Badge>
  ) : (
    <Badge tone="critical" icon={<XCircle className={I} />}>{badLabel}</Badge>
  );
}

/** SLO / budget state from a compliance value against a target. */
export function SloBadge({ sli, target }: { sli: number | null; target: number }) {
  if (sli === null) return <Badge tone="neutral" icon={<CircleSlash className={I} />}>No data</Badge>;
  if (sli >= target) return <Badge tone="good" icon={<CheckCircle2 className={I} />}>Meeting target</Badge>;
  return <Badge tone="critical" icon={<XCircle className={I} />}>Below target</Badge>;
}
