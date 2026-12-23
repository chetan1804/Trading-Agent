import { useCallback, useEffect, useState } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { DashboardPayload, MonitoringPayload } from "../api/types";

const REFRESH_INTERVAL_MS = 30_000;

/** Loads the dashboard and monitoring overviews now and every 30 seconds. */
export function useDashboard() {
  const [data, setData] = useState<DashboardPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [loading, setLoading] = useState(true);
  const [monitoring, setMonitoring] = useState<MonitoringPayload | null>(null);
  const [monitoringError, setMonitoringError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const response = await apiFetch("/api/dashboard/overview");
      await ensureOk(response, false);
      setData((await response.json()) as DashboardPayload);
      setError(null);
      setUpdatedAt(new Date());
    } catch (fetchError) {
      setError(errorMessage(fetchError, "Request failed"));
    } finally {
      setLoading(false);
    }
    try {
      const response = await apiFetch("/api/monitoring/overview");
      await ensureOk(response, false);
      setMonitoring((await response.json()) as MonitoringPayload);
      setMonitoringError(null);
    } catch (fetchError) {
      setMonitoringError(errorMessage(fetchError, "Request failed"));
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), REFRESH_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [refresh]);

  return { data, error, updatedAt, loading, monitoring, monitoringError, refresh };
}
