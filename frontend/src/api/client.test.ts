import { describe, expect, it, vi } from "vitest";

import { fakeApi } from "../test/fakeApi";
import { API_KEY_REQUIRED_EVENT, API_KEY_STORAGE, apiFetch, ensureOk, saveApiKey } from "./client";

describe("apiFetch", () => {
  it("sends no key header when no key is saved", async () => {
    const fetchMock = fakeApi({ "/api/x": { body: {} } });
    await apiFetch("/api/x");
    expect(new Headers(fetchMock.mock.calls[0][1]?.headers).has("X-API-Key")).toBe(false);
  });

  it("adds the key saved for this tab and keeps other headers", async () => {
    saveApiKey("secret-key");
    const fetchMock = fakeApi({ "/api/x": { body: {} } });
    await apiFetch("/api/x", { headers: { "Content-Type": "application/json" } });
    const headers = new Headers(fetchMock.mock.calls[0][1]?.headers);
    expect(headers.get("X-API-Key")).toBe("secret-key");
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(window.sessionStorage.getItem(API_KEY_STORAGE)).toBe("secret-key");
  });

  it("announces a 401 so the page can ask for a key", async () => {
    fakeApi({ "/api/x": { status: 401 } });
    const listener = vi.fn();
    window.addEventListener(API_KEY_REQUIRED_EVENT, listener);
    await expect(apiFetch("/api/x")).rejects.toThrow("An API key is required");
    window.removeEventListener(API_KEY_REQUIRED_EVENT, listener);
    expect(listener).toHaveBeenCalledOnce();
  });

  it("says the saved key was rejected when one was sent", async () => {
    saveApiKey("old-key");
    fakeApi({ "/api/x": { status: 401 } });
    await expect(apiFetch("/api/x")).rejects.toThrow("The saved API key was rejected");
  });
});

describe("ensureOk", () => {
  it("uses the API's detail message, or the status code", async () => {
    const withDetail = new Response(JSON.stringify({ detail: "no active registered model" }), { status: 404 });
    await expect(ensureOk(withDetail)).rejects.toThrow("no active registered model");
    await expect(ensureOk(new Response("not json", { status: 500 }))).rejects.toThrow("API returned 500");
    await expect(ensureOk(new Response("{}", { status: 200 }))).resolves.toBeUndefined();
  });

  it("joins the messages of a validation error list", async () => {
    const invalid = new Response(
      JSON.stringify({ detail: [{ loc: ["query", "symbol"], msg: "Value error, symbol 'TCS.XX' has an unknown exchange suffix" }] }),
      { status: 422 },
    );
    await expect(ensureOk(invalid)).rejects.toThrow("symbol 'TCS.XX' has an unknown exchange suffix");
  });
});
