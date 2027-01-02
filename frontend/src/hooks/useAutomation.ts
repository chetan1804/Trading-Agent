import { useCallback, useEffect, useState } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { AutomationRun, SchedulesPayload } from "../api/types";

const RECENT_RUNS = 10;

/** Strategy schedules, whether trading is on, and the latest automation runs. */
export function useAutomation() {
  const [schedules, setSchedules] = useState<SchedulesPayload | null>(null);
  const [runs, setRuns] = useState<AutomationRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const [scheduleResponse, runResponse] = await Promise.all([
        apiFetch("/api/strategy-schedules"),
        apiFetch(`/api/automation-runs?limit=${RECENT_RUNS}`),
      ]);
      await ensureOk(scheduleResponse);
      await ensureOk(runResponse);
      setSchedules((await scheduleResponse.json()) as SchedulesPayload);
      setRuns(((await runResponse.json()) as { runs: AutomationRun[] }).runs);
      setError(null);
    } catch (fetchError) {
      setError(errorMessage(fetchError, "Automation data unavailable"));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { schedules, runs, error, reload };
}
