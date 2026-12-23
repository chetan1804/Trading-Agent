import type { ReactNode } from "react";

export function Metric({
  label,
  value,
  note,
  tone,
}: {
  label: string;
  value: string;
  note: string;
  tone?: "positive" | "negative";
}) {
  return (
    <article className={`metric-card${tone ? ` metric-card--${tone}` : ""}`}>
      <span>{label}</span>
      <strong className={tone ? `${tone}-text` : ""}>{value}</strong>
      <small>{note}</small>
    </article>
  );
}

export function EmptyState({ children }: { children: ReactNode }) {
  return (
    <div className="empty-state">
      <span aria-hidden="true">◌</span>
      <p>{children}</p>
    </div>
  );
}

export function BacktestMetric({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}
