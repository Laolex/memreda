/** Thin fetch wrapper. Every failure becomes an `ApiError` carrying the server's stable
 * problem `code`, so screens can show exactly what happened. Nothing is retried silently. */

import { clearToken, getToken } from "../auth/token";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string | undefined;
  readonly correlationId: string | undefined;
  readonly extensions: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    title: string,
    detail?: string,
    correlationId?: string,
    extensions: Record<string, unknown> = {},
  ) {
    super(title);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.correlationId = correlationId;
    this.extensions = extensions;
  }

  /** True when retrying the same request later may succeed (server says so). */
  get retryable(): boolean {
    return this.extensions.retryable === true || this.status === 503 || this.status === 0;
  }
}

type Query = Record<string, string | number | boolean | readonly string[] | null | undefined>;

export function withQuery(path: string, query?: Query): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) for (const v of value as string[]) params.append(key, v);
    else params.append(key, String(value));
  }
  const text = params.toString();
  return text ? `${path}?${text}` : path;
}

async function parseProblem(response: Response): Promise<ApiError> {
  const correlation = response.headers.get("X-Correlation-ID") ?? undefined;
  try {
    const body = (await response.json()) as Record<string, unknown>;
    const { code, title, detail, correlation_id, ...rest } = body;
    // Standard problem members are shown in their own places, not as extensions.
    delete rest.status;
    delete rest.type;
    delete rest.instance;
    return new ApiError(
      response.status,
      typeof code === "string" ? code : "http_error",
      typeof title === "string" ? title : response.statusText,
      typeof detail === "string" ? detail : undefined,
      typeof correlation_id === "string" ? correlation_id : correlation,
      rest,
    );
  } catch {
    return new ApiError(response.status, "http_error", response.statusText || "Request failed");
  }
}

export interface RequestOptions {
  method?: "GET" | "POST";
  query?: Query;
  json?: unknown;
  body?: BodyInit;
  headers?: Record<string, string>;
  signal?: AbortSignal;
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...options.headers };
  const token = getToken();
  if (token && !headers.Authorization) headers.Authorization = token;
  let body = options.body;
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.json);
  }
  let response: Response;
  try {
    response = await fetch(withQuery(path, options.query), {
      method: options.method ?? "GET",
      headers,
      ...(body !== undefined ? { body } : {}),
      ...(options.signal ? { signal: options.signal } : {}),
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError(
      0,
      "network_error",
      "Cannot reach the server",
      "Check your connection and that the backend is running.",
    );
  }
  if (response.status === 401) {
    const problem = await parseProblem(response);
    if (problem.code === "expired_credentials" || problem.code === "invalid_credentials") {
      clearToken();
    }
    throw problem;
  }
  if (!response.ok) throw await parseProblem(response);
  return (await response.json()) as T;
}

export const api = {
  get: <T>(path: string, query?: Query, signal?: AbortSignal) =>
    request<T>(path, { query, ...(signal ? { signal } : {}) }),
  post: <T>(path: string, json?: unknown, query?: Query) =>
    request<T>(path, { method: "POST", json, query }),
};
