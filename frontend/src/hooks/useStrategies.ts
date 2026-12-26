import { useEffect, useState } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { StrategyInfo } from "../api/types";

/** The strategy list from GET /api/strategies, loaded once. */
export function useStrategies() {
  const [strategies, setStrategies] = useState<StrategyInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    apiFetch("/api/strategies")
      .then(async (response) => {
        await ensureOk(response);
        const payload = (await response.json()) as { strategies: StrategyInfo[] };
        if (current) setStrategies(payload.strategies);
      })
      .catch((fetchError) => {
        if (current) setError(errorMessage(fetchError, "Strategy list unavailable"));
      });
    return () => {
      current = false;
    };
  }, []);

  return { strategies, error };
}
