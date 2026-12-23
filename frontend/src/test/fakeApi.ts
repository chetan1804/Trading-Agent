import { vi } from "vitest";

type Reply = { status?: number; body?: unknown };
type Handler = (request: { path: string; init: RequestInit; headers: Headers }) => Reply;

/**
 * Replaces fetch with a fake API. Each handler matches a path prefix (query string
 * included in the path). Unmatched requests get 404. Returns the fetch mock.
 */
export function fakeApi(routes: Record<string, Handler | Reply>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = String(input);
    const match = Object.keys(routes)
      .filter((prefix) => path.startsWith(prefix))
      .sort((a, b) => b.length - a.length)[0];
    const route = match === undefined ? { status: 404, body: { detail: "not found" } } : routes[match];
    const reply = typeof route === "function" ? route({ path, init, headers: new Headers(init.headers) }) : route;
    return new Response(JSON.stringify(reply.body ?? {}), {
      status: reply.status ?? 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** The parsed JSON body of the n-th call to the fetch mock for a path prefix. */
export function sentBody(fetchMock: ReturnType<typeof fakeApi>, prefix: string, index = 0) {
  const call = fetchMock.mock.calls.filter(([input]) => String(input).startsWith(prefix))[index];
  return JSON.parse(String(call?.[1]?.body));
}
