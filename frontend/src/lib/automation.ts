import type { AutomationRun } from "../api/types";

export type ScheduleForm = {
  symbol: string;
  strategyId: string;
  stopLossPercent: string;
  takeProfitPercent: string;
};

export const DEFAULT_SCHEDULE_FORM: ScheduleForm = {
  symbol: "",
  strategyId: "",
  stopLossPercent: "2",
  takeProfitPercent: "",
};

/** The POST /api/strategy-schedules body for the form, or the reason it cannot be sent. */
export function scheduleBody(form: ScheduleForm): { body?: Record<string, unknown>; error?: string } {
  const symbol = form.symbol.trim().toUpperCase();
  if (!symbol) return { error: "Enter a symbol, such as TCS.NS" };
  if (!form.strategyId) return { error: "Choose a strategy" };
  const stopLoss = Number(form.stopLossPercent);
  if (!form.stopLossPercent.trim() || !(stopLoss > 0 && stopLoss < 100)) {
    return { error: "Stop-loss must be more than 0% and less than 100%" };
  }
  const body: Record<string, unknown> = {
    symbol,
    strategy_id: form.strategyId,
    stop_loss_fraction: stopLoss / 100,
  };
  if (form.takeProfitPercent.trim()) {
    const takeProfit = Number(form.takeProfitPercent);
    if (!(takeProfit > 0 && takeProfit <= 100)) {
      return { error: "Take-profit must be more than 0% and at most 100%, or left empty" };
    }
    body.take_profit_fraction = takeProfit / 100;
  }
  return { body };
}

function plural(count: number, word: string) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** One line saying what a pass did, from its summary counts. */
export function runSummary(run: AutomationRun) {
  const s = run.summary;
  if (run.status === "skipped") return "Nothing ran";
  const parts =
    run.kind === "schedules"
      ? [plural(s.schedules ?? 0, "schedule"), `${plural(s.orders_staged ?? 0, "order")} staged`]
      : [plural(s.bars ?? 0, "bar"), plural(s.fills ?? 0, "fill"), `${s.cancelled ?? 0} cancelled`];
  if (s.errors) parts.push(plural(s.errors, "error"));
  return parts.join(" · ");
}

export function istDateTime(timestamp: string) {
  return new Date(timestamp).toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fractionPercent(fraction: number | null) {
  return fraction == null ? "—" : `${Number((fraction * 100).toFixed(2))}%`;
}
