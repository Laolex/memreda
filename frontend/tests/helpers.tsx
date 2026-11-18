import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

/** TEST DOUBLE. Stands in for the network inside unit tests only; the shipped UI never
 * contains canned responses. Real behaviour is verified by the Playwright suite against
 * the real backend and PostgreSQL. */
export type StubResponse = { status?: number; body?: unknown; headers?: Record<string, string> };
export type Routes = Record<string, StubResponse | (() => StubResponse)>;

export function stubFetch(routes: Routes) {
  const calls: string[] = [];
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const impl = vi.fn((input: string | URL | Request, _init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push(url);
    const path = url.split("?")[0] ?? url;
    const hit = routes[url] ?? routes[path];
    if (!hit) {
      return Promise.resolve(
        new Response(JSON.stringify({ code: "test_unrouted", title: `no stub for ${url}` }), {
          status: 599,
        }),
      );
    }
    const r = typeof hit === "function" ? hit() : hit;
    return Promise.resolve(
      new Response(JSON.stringify(r.body ?? {}), {
        status: r.status ?? 200,
        headers: { "Content-Type": "application/json", ...r.headers },
      }),
    );
  });
  vi.stubGlobal("fetch", impl);
  return { calls, impl };
}

export function problem(status: number, code: string, title: string, extra: object = {}) {
  return { status, body: { status, code, title, correlation_id: "cid-123", ...extra } };
}

export function renderApp(ui: ReactElement, route = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
      </QueryClientProvider>,
    ),
  };
}
