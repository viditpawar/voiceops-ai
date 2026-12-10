"use client";

import { Table2, LineChart as LineIcon } from "lucide-react";
import { type ReactNode, useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  type TooltipContentProps,
  XAxis,
  YAxis,
} from "recharts";
import { Card, Table, Td, Th, cx } from "./ui";

/** Categorical slots in fixed order. Color follows the entity, never its rank. */
export const SERIES = [
  "var(--series-1)",
  "var(--series-2)",
  "var(--series-3)",
  "var(--series-4)",
  "var(--series-5)",
  "var(--series-6)",
  "var(--series-7)",
  "var(--series-8)",
] as const;

export interface SeriesDef {
  key: string;
  label: string;
  color: string;
}

type Row = Record<string, unknown>;

interface ChartProps {
  data: readonly object[];
  xKey: string;
  series: SeriesDef[];
  kind: "line" | "area" | "bar";
  stacked?: boolean;
  height?: number;
  formatX: (v: string) => string;
  formatTooltipX?: (v: string) => string;
  formatY: (v: number) => string;
  formatValue?: (v: number) => string;
  yDomain?: [number | "auto" | "dataMin" | "dataMax", number | "auto" | "dataMin" | "dataMax"];
  reference?: { y: number; label: string }[];
  layout?: "horizontal" | "vertical";
}

function ChartTooltip({
  active,
  payload,
  label,
  formatLabel,
  formatValue,
  series,
}: TooltipContentProps<number, string> & {
  formatLabel: (v: string) => string;
  formatValue: (v: number) => string;
  series: SeriesDef[];
}) {
  if (!active || !payload?.length) return null;
  const byKey = new Map(payload.map((p) => [String(p.dataKey), p.value]));
  return (
    <div className="min-w-40 rounded-md border border-border bg-surface px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium text-ink">{formatLabel(String(label))}</div>
      <ul className="space-y-0.5">
        {series.map((s) => {
          const v = byKey.get(s.key);
          return (
            <li key={s.key} className="flex items-center justify-between gap-4">
              <span className="flex items-center gap-1.5 text-ink-2">
                <span className="inline-block size-2 rounded-full" style={{ background: s.color }} aria-hidden />
                {s.label}
              </span>
              <span className="tabular font-medium text-ink">
                {typeof v === "number" ? formatValue(v) : "—"}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function Legend({ series }: { series: SeriesDef[] }) {
  if (series.length < 2) return null;
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2" aria-label="Legend">
      {series.map((s) => (
        <li key={s.key} className="flex items-center gap-1.5">
          <span className="inline-block h-2 w-3 rounded-sm" style={{ background: s.color }} aria-hidden />
          {s.label}
        </li>
      ))}
    </ul>
  );
}

export function Chart(props: ChartProps) {
  const {
    data,
    xKey,
    series,
    kind,
    stacked,
    height = 240,
    formatX,
    formatY,
    yDomain,
    reference,
    layout = "horizontal",
  } = props;
  const formatValue = props.formatValue ?? formatY;
  const formatTooltipX = props.formatTooltipX ?? formatX;
  const vertical = layout === "vertical";

  const axes = vertical
    ? [
        <XAxis
          key="x"
          type="number"
          tickFormatter={formatY}
          tickLine={false}
          axisLine={{ stroke: "var(--axis)" }}
          domain={yDomain}
        />,
        <YAxis
          key="y"
          type="category"
          dataKey={xKey}
          tickFormatter={formatX}
          tickLine={false}
          axisLine={false}
          width={130}
        />,
      ]
    : [
        <XAxis
          key="x"
          dataKey={xKey}
          tickFormatter={formatX}
          tickLine={false}
          axisLine={{ stroke: "var(--axis)" }}
          minTickGap={28}
        />,
        <YAxis
          key="y"
          tickFormatter={formatY}
          tickLine={false}
          axisLine={false}
          width={56}
          domain={yDomain}
        />,
      ];

  const common = [
    <CartesianGrid
      key="grid"
      stroke="var(--grid)"
      strokeDasharray="0"
      vertical={vertical}
      horizontal={!vertical}
    />,
    ...axes,
    <Tooltip
      key="tooltip"
      cursor={kind === "bar" ? { fill: "var(--surface-2)" } : { stroke: "var(--axis)", strokeWidth: 1 }}
      content={(p) => (
        <ChartTooltip
          {...(p as TooltipContentProps<number, string>)}
          formatLabel={formatTooltipX}
          formatValue={formatValue}
          series={series}
        />
      )}
      isAnimationActive={false}
    />,
    ...(reference ?? []).map((r) => (
      <ReferenceLine
        key={`ref-${r.label}`}
        {...(vertical ? { x: r.y } : { y: r.y })}
        stroke="var(--ink-2)"
        strokeDasharray="4 4"
        strokeWidth={1}
        label={{ value: r.label, position: vertical ? "top" : "insideTopRight", fill: "var(--ink-2)", fontSize: 11 }}
      />
    )),
  ];

  const margin = { top: 8, right: 12, bottom: 0, left: 0 };
  let chart: ReactNode;
  if (kind === "line") {
    chart = (
      <LineChart data={data as Row[]} margin={margin}>
        {common}
        {series.map((s) => (
          <Line
            key={s.key}
            type="monotone"
            dataKey={s.key}
            name={s.label}
            stroke={s.color}
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4, stroke: "var(--surface)", strokeWidth: 2 }}
            connectNulls={false}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    );
  } else if (kind === "area") {
    chart = (
      <AreaChart data={data as Row[]} margin={margin}>
        {common}
        {series.map((s) => (
          <Area
            key={s.key}
            type="monotone"
            dataKey={s.key}
            name={s.label}
            stackId={stacked ? "a" : undefined}
            stroke={s.color}
            strokeWidth={2}
            fill={s.color}
            fillOpacity={0.15}
            activeDot={{ r: 4, stroke: "var(--surface)", strokeWidth: 2 }}
            isAnimationActive={false}
          />
        ))}
      </AreaChart>
    );
  } else {
    chart = (
      <BarChart data={data as Row[]} margin={margin} layout={layout} barCategoryGap="20%">
        {common}
        {series.map((s, i) => {
          const isEnd = !stacked || i === series.length - 1;
          const radius: [number, number, number, number] = isEnd
            ? vertical
              ? [0, 4, 4, 0]
              : [4, 4, 0, 0]
            : [0, 0, 0, 0];
          return (
            <Bar
              key={s.key}
              dataKey={s.key}
              name={s.label}
              stackId={stacked ? "a" : undefined}
              fill={s.color}
              stroke="var(--surface)"
              strokeWidth={stacked ? 1 : 0}
              radius={radius}
              maxBarSize={vertical ? 18 : 28}
              isAnimationActive={false}
            />
          );
        })}
      </BarChart>
    );
  }

  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        {chart as React.ReactElement}
      </ResponsiveContainer>
    </div>
  );
}

/** A chart card with a legend (2+ series) and a table view for screen readers and exact values. */
export function ChartCard({
  title,
  subtitle,
  caveat,
  actions,
  className,
  empty,
  ...chart
}: ChartProps & {
  title: string;
  subtitle?: ReactNode;
  caveat?: ReactNode;
  actions?: ReactNode;
  className?: string;
  empty?: ReactNode;
}) {
  const [asTable, setAsTable] = useState(false);
  const formatValue = chart.formatValue ?? chart.formatY;
  const toggle = (
    <button
      type="button"
      onClick={() => setAsTable((v) => !v)}
      className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-ink-2 hover:bg-surface-2 hover:text-ink"
      aria-pressed={asTable}
      title={asTable ? "Show chart" : "Show as table"}
    >
      {asTable ? <LineIcon className="size-3.5" aria-hidden /> : <Table2 className="size-3.5" aria-hidden />}
      {asTable ? "Chart" : "Table"}
    </button>
  );
  const hasData = chart.data.length > 0;
  return (
    <Card
      title={title}
      subtitle={subtitle}
      className={className}
      actions={
        <>
          {actions}
          {hasData ? toggle : null}
        </>
      }
    >
      {!hasData ? (
        (empty ?? <p className="py-10 text-center text-sm text-ink-2">No data in this time range.</p>)
      ) : asTable ? (
        <Table className="max-h-72 overflow-y-auto">
          <thead>
            <tr>
              <Th>{chart.layout === "vertical" ? "Name" : "Time"}</Th>
              {chart.series.map((s) => (
                <Th key={s.key} align="right">
                  {s.label}
                </Th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(chart.data as Row[]).map((row, i) => (
              <tr key={i}>
                <Td>{(chart.formatTooltipX ?? chart.formatX)(String(row[chart.xKey]))}</Td>
                {chart.series.map((s) => (
                  <Td key={s.key} align="right">
                    {typeof row[s.key] === "number" ? formatValue(row[s.key] as number) : "—"}
                  </Td>
                ))}
              </tr>
            ))}
          </tbody>
        </Table>
      ) : (
        <div className="space-y-3">
          <Legend series={chart.series} />
          <Chart {...chart} />
        </div>
      )}
      {caveat ? <p className={cx("mt-3 text-xs text-ink-2")}>{caveat}</p> : null}
    </Card>
  );
}

/** Horizontal meter for a ratio against a limit (budget, error budget). */
export function Meter({
  value,
  max = 1,
  label,
  tone,
}: {
  value: number | null;
  max?: number;
  label: string;
  tone: "good" | "warning" | "serious" | "critical";
}) {
  const pct = value === null ? 0 : Math.max(0, Math.min(1, value / max)) * 100;
  const fill = { good: "bg-good", warning: "bg-warning", serious: "bg-serious", critical: "bg-critical" }[tone];
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value ?? undefined}
      className="h-2 w-full overflow-hidden rounded-full bg-surface-2"
    >
      <div className={cx("h-full rounded-full", fill)} style={{ width: `${pct}%` }} />
    </div>
  );
}
