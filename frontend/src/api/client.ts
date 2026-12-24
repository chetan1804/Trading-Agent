export const API_ORIGIN = (import.meta.env.VITE_API_URL as string | undefined)?.trim() || "";
// The key is typed in by the user and kept for this browser tab only. It is never
// built into the bundle, where anyone who can load the page could read it.
export const API_KEY_STORAGE = "trading-agent.api-key";
export const API_KEY_REQUIRED_EVENT = "trading-agent:api-key-required";

export function storedApiKey() {
  try {
    return window.sessionStorage.getItem(API_KEY_STORAGE) ?? "";
  } catch {
    return "";
  }
}

export function saveApiKey(key: string | null) {
  try {
    if (key) window.sessionStorage.setItem(API_KEY_STORAGE, key);
    else window.sessionStorage.removeItem(API_KEY_STORAGE);
  } catch {
    // Storage can be blocked; the key then lasts until the page reloads.
  }
}

export async function apiFetch(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  const key = storedApiKey();
  if (key) headers.set("X-API-Key", key);
  const response = await fetch(`${API_ORIGIN}${path}`, { ...init, headers });
  if (response.status === 401) {
    window.dispatchEvent(new Event(API_KEY_REQUIRED_EVENT));
    throw new Error(key ? "The saved API key was rejected" : "An API key is required");
  }
  return response;
}

type ApiDetail = string | { msg?: string }[] | undefined;

/** The API's error text: a plain detail, or the messages of a validation error list. */
function detailMessage(detail: ApiDetail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => item?.msg).filter(Boolean);
    if (messages.length) return messages.join("; ");
  }
  return undefined;
}

/** Throws with the API's `detail` message, or the status code, unless the response is OK. */
export async function ensureOk(response: Response, useDetail = true) {
  if (response.ok) return;
  const detail = useDetail
    ? detailMessage(((await response.json().catch(() => ({}))) as { detail?: ApiDetail }).detail)
    : undefined;
  throw new Error(detail ?? `API returned ${response.status}`);
}

export function errorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}
