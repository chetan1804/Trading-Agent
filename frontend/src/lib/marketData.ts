import type { Freshness } from "../api/types";

const SOURCE_NAMES: Record<string, string> = {
  yahoo: "Yahoo Finance",
  ingest: "Uploaded bars",
  synthetic: "Synthetic sample",
};

/** A readable name for a data_source value such as "yahoo" or "ingest+yahoo". */
export function sourceLabel(source: string) {
  return source
    .split("+")
    .map((part) => SOURCE_NAMES[part] ?? part)
    .join(" + ");
}

/** Only NSE (.NS) and BSE (.BO) symbols can be synced from Yahoo Finance. */
export function canSync(symbol: string) {
  return /^[A-Z0-9][A-Z0-9&-]{0,19}\.(NS|BO)$/.test(symbol.trim().toUpperCase());
}

/** An IST calendar date such as "2026-12-24", formatted for India. */
export function istDay(day: string) {
  return new Date(`${day}T12:00:00+05:30`).toLocaleDateString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export function freshnessText(freshness: Freshness) {
  if (!freshness.stale) return "Up to date with the last completed session.";
  const sessions = freshness.sessions_behind === 1 ? "session" : "sessions";
  return `${freshness.sessions_behind} ${sessions} behind: the last completed session was ${istDay(freshness.last_completed_session)}.`;
}
