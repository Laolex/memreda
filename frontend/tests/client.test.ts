import { describe, expect, it } from "vitest";

import { ApiError, api, request, withQuery } from "../src/api/client";
import { getToken, setToken } from "../src/auth/token";
import { problem, stubFetch } from "./helpers";

describe("withQuery", () => {
  it("encodes values, repeats arrays and drops empties", () => {
    expect(withQuery("/x", { a: "1 2", b: ["u", "v"], c: "", d: undefined, e: null, f: 0 })).toBe(
      "/x?a=1+2&b=u&b=v&f=0",
    );
    expect(withQuery("/x")).toBe("/x");
    expect(withQuery("/x", { as_of: "2026-02-01T00:00:00.000001+00:00" })).toContain("%2B00%3A00");
  });
});

describe("request", () => {
  it("sends the stored token as the Authorization header", async () => {
    const { impl } = stubFetch({ "/api/v1/me": { body: { ok: true } } });
    setToken("Dev abc.def");
    await api.get("/api/v1/me");
    const init = impl.mock.calls[0]?.[1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe("Dev abc.def");
  });

  it("prefers an explicit header, which is how sign-in verifies a token before storing it", async () => {
    const { impl } = stubFetch({ "/api/v1/me": { body: {} } });
    setToken("Dev stored");
    await request("/api/v1/me", { headers: { Authorization: "Dev candidate" } });
    const init = impl.mock.calls[0]?.[1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe("Dev candidate");
  });

  it("turns a problem+json body into an ApiError with code, detail and reference", async () => {
    stubFetch({
      "/p": problem(409, "duplicate_import", "Duplicate", {
        detail: "same file",
        existing_batch_id: "b-1",
        retryable: false,
      }),
    });
    const error = await api.get("/p").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    const e = error as ApiError;
    expect([e.status, e.code, e.detail, e.correlationId]).toEqual([409, "duplicate_import", "same file", "cid-123"]);
    expect(e.extensions.existing_batch_id).toBe("b-1");
    expect(e.extensions).not.toHaveProperty("status"); // standard members are not extensions
    expect(e.retryable).toBe(false);
  });

  it("copes with a non-JSON error body", async () => {
    const impl = (await import("vitest")).vi.fn(() =>
      Promise.resolve(new Response("<html>bad gateway</html>", { status: 502, statusText: "Bad Gateway" })),
    );
    (await import("vitest")).vi.stubGlobal("fetch", impl);
    const e = (await api.get("/p").catch((x: unknown) => x)) as ApiError;
    expect([e.status, e.code, e.message]).toEqual([502, "http_error", "Bad Gateway"]);
  });

  it("clears an expired or invalid token on 401, but keeps it for other 401s", async () => {
    setToken("Dev old");
    stubFetch({ "/a": problem(401, "expired_credentials", "Authentication required") });
    await api.get("/a").catch(() => undefined);
    expect(getToken()).toBeNull();

    setToken("Dev keep");
    stubFetch({ "/b": problem(401, "unauthenticated", "Authentication required") });
    await api.get("/b").catch(() => undefined);
    expect(getToken()).toBe("Dev keep");
  });

  it("treats 503 and server-flagged conflicts as retryable, validation errors as not", () => {
    expect(new ApiError(503, "x", "t").retryable).toBe(true);
    expect(new ApiError(409, "x", "t", undefined, undefined, { retryable: true }).retryable).toBe(true);
    expect(new ApiError(422, "x", "t").retryable).toBe(false);
    expect(new ApiError(0, "network_error", "t").retryable).toBe(true);
  });
});
