import { useEffect, useState } from "react";

import { API_KEY_REQUIRED_EVENT, saveApiKey, storedApiKey } from "../api/client";

/** Tracks whether the API asked for a key and whether this tab has one saved. */
export function useApiKey(onChange: () => void) {
  const [apiKeyNeeded, setApiKeyNeeded] = useState(false);
  const [hasApiKey, setHasApiKey] = useState(() => Boolean(storedApiKey()));

  useEffect(() => {
    const requireKey = () => setApiKeyNeeded(true);
    window.addEventListener(API_KEY_REQUIRED_EVENT, requireKey);
    return () => window.removeEventListener(API_KEY_REQUIRED_EVENT, requireKey);
  }, []);

  const acceptKey = (key: string) => {
    saveApiKey(key);
    setHasApiKey(true);
    setApiKeyNeeded(false);
    onChange();
  };

  const forgetKey = () => {
    saveApiKey(null);
    setHasApiKey(false);
    onChange();
  };

  return { apiKeyNeeded, hasApiKey, acceptKey, forgetKey };
}
