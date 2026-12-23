import type { SingleBacktestPayload } from "../api/types";

const money = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 2,
});

export function formatMoney(value?: number | null) {
  return value == null ? "—" : money.format(value);
}

export function amountTone(value?: number): "positive" | "negative" | "neutral" {
  if (value == null || value === 0) return "neutral";
  return value > 0 ? "positive" : "negative";
}

/** CSS class for a signed amount: green when positive, red when negative. */
export function amountClass(value?: number) {
  const tone = amountTone(value);
  return tone === "neutral" ? "" : `${tone}-text`;
}

export function clampedPercent(value: number, maximum: number) {
  if (!Number.isFinite(value) || !Number.isFinite(maximum) || maximum <= 0) return 0;
  return Math.max(0, Math.min(100, (value / maximum) * 100));
}

export function riskMeterTone(value: number, maximum: number) {
  const utilization = clampedPercent(value, maximum);
  if (utilization >= 100) return "blocked";
  if (utilization >= 80) return "warning";
  return "clear";
}

export function percent(fraction: number, digits = 2) {
  return `${(fraction * 100).toFixed(digits)}%`;
}

export function istDate(timestamp: string) {
  return new Date(timestamp).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" });
}

export function equityPolyline(points: SingleBacktestPayload["equity_curve"]) {
  if (points.length < 2) return "";
  const values = points.map((point) => point.equity);
  const min = Math.min(...values);
  const range = Math.max(...values) - min || 1;
  return values
    .map((value, index) => {
      const x = (index / (values.length - 1)) * 740 + 10;
      const y = 160 - ((value - min) / range) * 140;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}
