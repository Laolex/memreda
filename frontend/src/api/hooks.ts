import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { api, ApiError, request } from "./client";
import type {
  BatchDetail,
  BatchPage,
  CatalogFinding,
  CatalogSummary,
  CommitResult,
  DailySalesPage,
  DataQuality,
  DatasetKind,
  Alias,
  Conversion,
  IssueCode,
  IssuePage,
  Me,
  Product,
  ProductTerms,
  Profile,
  ProfileFull,
  Preview,
  PreviewRequest,
  RawRow,
  Store,
  UnresolvedReference,
  BatchSummary,
  Backtest,
  BacktestRequest,
  ForecastRunCreated,
  ForecastRunRequest,
  RunDetail,
  RunPage,
  StoredSeries,
  VerifyResult,
} from "./types";

const V1 = "/api/v1";

export const keys = {
  me: ["me"] as const,
  stores: ["stores"] as const,
  products: (q: string) => ["products", q] as const,
  conversions: (id: string) => ["conversions", id] as const,
  aliases: (id: string) => ["aliases", id] as const,
  terms: (id: string) => ["terms", id] as const,
  summary: ["catalog", "summary"] as const,
  findings: ["catalog", "findings"] as const,
  profiles: (kind: string) => ["profiles", kind] as const,
  batches: (store: string, states: string) => ["batches", store, states] as const,
  batch: (id: string) => ["batch", id] as const,
  issues: (id: string, run: number, severity: string, code: string) =>
    ["issues", id, run, severity, code] as const,
  unresolved: (store: string) => ["unresolved", store] as const,
  quality: (store: string, from: string, to: string, asOf: string) =>
    ["quality", store, from, to, asOf] as const,
};

/** Never retry a request that failed for a reason retrying cannot fix. */
export const retryPolicy = (count: number, error: unknown): boolean =>
  error instanceof ApiError && error.retryable && count < 2;

export const useMe = () =>
  useQuery({ queryKey: keys.me, queryFn: ({ signal }) => api.get<Me>(`${V1}/me`, undefined, signal) });

export const useStores = () =>
  useQuery({
    queryKey: keys.stores,
    queryFn: ({ signal }) => api.get<Store[]>(`${V1}/stores`, { limit: 200 }, signal),
  });

export const useProducts = (q: string, limit: number) =>
  useQuery({
    queryKey: [...keys.products(q), limit],
    queryFn: ({ signal }) => api.get<Product[]>(`${V1}/products`, { q, limit }, signal),
    placeholderData: keepPreviousData,
  });

export const useConversions = (id: string | undefined) =>
  useQuery({
    queryKey: keys.conversions(id ?? ""),
    enabled: !!id,
    queryFn: ({ signal }) =>
      api.get<Conversion[]>(`${V1}/products/${id ?? ""}/unit-conversions`, undefined, signal),
  });

export const useAliases = (id: string | undefined) =>
  useQuery({
    queryKey: keys.aliases(id ?? ""),
    enabled: !!id,
    queryFn: ({ signal }) =>
      api.get<Alias[]>(`${V1}/products/${id ?? ""}/aliases`, undefined, signal),
  });

export const useProductTerms = (id: string | undefined) =>
  useQuery({
    queryKey: keys.terms(id ?? ""),
    enabled: !!id,
    queryFn: ({ signal }) =>
      api.get<ProductTerms>(`${V1}/products/${id ?? ""}/supplier-terms`, undefined, signal),
  });

export const useCatalogSummary = () =>
  useQuery({
    queryKey: keys.summary,
    queryFn: ({ signal }) => api.get<CatalogSummary>(`${V1}/catalog/summary`, undefined, signal),
  });

export const useCatalogFindings = () =>
  useQuery({
    queryKey: keys.findings,
    queryFn: ({ signal }) => api.get<CatalogFinding[]>(`${V1}/catalog/findings`, undefined, signal),
  });

export const useProfiles = (kind: DatasetKind | "") =>
  useQuery({
    queryKey: keys.profiles(kind),
    queryFn: ({ signal }) =>
      api.get<Profile[]>(`${V1}/mapping-profiles`, kind ? { kind } : undefined, signal),
  });

export const useProfileFull = (id: string | undefined) =>
  useQuery({
    queryKey: ["profile", id ?? ""],
    enabled: !!id,
    queryFn: ({ signal }) =>
      api.get<ProfileFull>(`${V1}/mapping-profiles/${id ?? ""}`, undefined, signal),
  });

export const useBatches = (store: string, states: readonly string[], limit = 50) =>
  useQuery({
    queryKey: [...keys.batches(store, states.join(",")), limit],
    queryFn: ({ signal }) =>
      api.get<BatchPage>(
        `${V1}/import-batches`,
        { store_id: store, state: states.length ? states : undefined, limit },
        signal,
      ),
    placeholderData: keepPreviousData,
  });

/** All batches, newest first, loaded page by page with the server's opaque cursor. */
export const useBatchesInfinite = (store: string, states: readonly string[]) =>
  useInfiniteQuery({
    queryKey: ["batches-infinite", store, states.join(",")],
    initialPageParam: "",
    queryFn: ({ pageParam, signal }) =>
      api.get<BatchPage>(
        `${V1}/import-batches`,
        {
          store_id: store,
          state: states.length ? states : undefined,
          cursor: pageParam,
          limit: 50,
        },
        signal,
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });

export const useBatch = (id: string | undefined) =>
  useQuery({
    queryKey: keys.batch(id ?? ""),
    enabled: !!id,
    queryFn: ({ signal }) =>
      api.get<BatchDetail>(`${V1}/import-batches/${id ?? ""}`, undefined, signal),
  });

export const useIssues = (
  id: string,
  run: number,
  severity: string,
  code: string,
  after: number | undefined,
) =>
  useQuery({
    queryKey: [...keys.issues(id, run, severity, code), after ?? 0],
    enabled: run > 0,
    queryFn: ({ signal }) =>
      api.get<IssuePage>(
        `${V1}/import-batches/${id}/issues`,
        { run, severity, code, after, limit: 100 },
        signal,
      ),
    placeholderData: keepPreviousData,
  });

export const useIssueCodes = () =>
  useQuery({
    queryKey: ["issue-codes"],
    staleTime: Infinity,
    queryFn: ({ signal }) => api.get<IssueCode[]>(`${V1}/issue-codes`, undefined, signal),
  });

export const useRawRow = (batchId: string, line: number | undefined) =>
  useQuery({
    queryKey: ["raw-row", batchId, line ?? 0],
    enabled: line !== undefined,
    queryFn: ({ signal }) =>
      api.get<RawRow>(`${V1}/import-batches/${batchId}/raw-rows/${String(line)}`, undefined, signal),
  });

export const useUnresolved = (store: string) =>
  useQuery({
    queryKey: keys.unresolved(store),
    queryFn: ({ signal }) =>
      api.get<UnresolvedReference[]>(
        `${V1}/ingestion/unresolved-references`,
        store ? { store_id: store } : undefined,
        signal,
      ),
  });

export const useDataQuality = (store: string, from: string, to: string, asOf: string) =>
  useQuery({
    queryKey: keys.quality(store, from, to, asOf),
    enabled: !!store,
    queryFn: ({ signal }) =>
      api.get<DataQuality>(
        `${V1}/data-quality`,
        { store_id: store, from, to, as_of: asOf },
        signal,
      ),
    placeholderData: keepPreviousData,
  });

export const useDailySales = (
  store: string,
  productId: string | undefined,
  from: string,
  to: string,
  asOf: string,
) =>
  useQuery({
    queryKey: ["daily-sales", store, productId ?? "", from, to, asOf],
    enabled: !!store && !!productId && !!from && !!to,
    queryFn: ({ signal }) =>
      api.get<DailySalesPage>(
        `${V1}/daily-sales`,
        { store_id: store, product_id: productId ? [productId] : [], from, to, as_of: asOf },
        signal,
      ),
  });

// ---------------------------------------------------------------- mutations

function useInvalidate() {
  const client = useQueryClient();
  return () => client.invalidateQueries();
}

export const useCreateProfile = () => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: { name: string; spec: unknown }) =>
      api.post<ProfileFull>(`${V1}/mapping-profiles`, input),
    onSuccess: invalidate,
  });
};

export const useUploadFile = () => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async (input: { storeId: string; profileId: string; file: File }) => {
      return request<BatchSummary>(`${V1}/import-batches`, {
        method: "POST",
        query: { store_id: input.storeId, profile_id: input.profileId },
        body: input.file,
        headers: {
          "Content-Type": "text/csv",
          // Sent as metadata only; percent-encoded so any file name is a valid header.
          "X-Original-Filename": encodeURIComponent(input.file.name),
        },
      });
    },
    onSuccess: invalidate,
  });
};

export const useValidate = () => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (batchId: string) =>
      api.post<BatchDetail>(`${V1}/import-batches/${batchId}/validate`),
    onSuccess: invalidate,
  });
};

/** `onCommitted` is a hook-level callback on purpose: committing replaces the screen that
 * called it, and per-call `mutate(..., { onSuccess })` callbacks are dropped on unmount. */
export const useCommit = (onCommitted?: (result: CommitResult) => void) => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: {
      batchId: string;
      validationRun: number;
      acceptPartial: boolean;
      coverage: { start_date: string; end_date: string } | null;
    }) =>
      api.post<CommitResult>(`${V1}/import-batches/${input.batchId}/commit`, {
        validation_run: input.validationRun,
        accept_partial: input.acceptPartial,
        ...(input.coverage ? { coverage: input.coverage } : {}),
      }),
    onSuccess: (result) => {
      onCommitted?.(result);
      return invalidate();
    },
  });
};

export const useReject = () => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (batchId: string) =>
      api.post<BatchDetail>(`${V1}/import-batches/${batchId}/reject`),
    onSuccess: invalidate,
  });
};

export const useRetract = () => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: { batchId: string; reason: string }) =>
      api.post<BatchDetail>(`${V1}/import-batches/${input.batchId}/retract`, {
        reason: input.reason,
      }),
    onSuccess: invalidate,
  });
};

export const useAddAlias = () => {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: { productId: string; sourceSystem: string; kind: "code" | "name"; value: string }) =>
      api.post<Alias>(`${V1}/products/${input.productId}/aliases`, {
        source_system: input.sourceSystem,
        kind: input.kind,
        value: input.value,
      }),
    onSuccess: invalidate,
  });
};

/** A forecast preview is a computation, not a stored record: it runs when the user asks for it
 * and nothing is cached server-side. It reads data but writes nothing, so it does not
 * invalidate other queries. */
export const useForecastPreview = () =>
  useMutation({
    mutationFn: (input: PreviewRequest) => api.post<Preview>(`${V1}/forecast-previews`, input),
  });

// ---------------------------------------------------------------- stored forecast runs (task 20)
export const useRuns = (store: string, limit = 20) =>
  useQuery({
    queryKey: ["runs", store, limit],
    queryFn: ({ signal }) =>
      api.get<RunPage>(`${V1}/forecast-runs`, { ...(store ? { store_id: store } : {}), limit }, signal),
  });

export const useRun = (id: string | undefined) =>
  useQuery({
    queryKey: ["run", id ?? ""],
    enabled: Boolean(id),
    queryFn: ({ signal }) => api.get<RunDetail>(`${V1}/forecast-runs/${id ?? ""}`, undefined, signal),
  });

export const useStoredSeries = (id: string | undefined) =>
  useQuery({
    queryKey: ["stored-series", id ?? ""],
    enabled: Boolean(id),
    queryFn: ({ signal }) =>
      api.get<StoredSeries>(`${V1}/forecast-series/${id ?? ""}`, undefined, signal),
  });

/** Stores the forecast as an immutable run. Idempotent per ``client_request_id``. */
export const useCreateRun = () => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: ForecastRunRequest) =>
      api.post<ForecastRunCreated>(`${V1}/forecast-runs`, input),
    onSuccess: () => client.invalidateQueries({ queryKey: ["runs"] }),
  });
};

/** Recomputes a stored run at its stored knowledge time. Writes nothing. */
export const useVerifyRun = () =>
  useMutation({
    mutationFn: (runId: string) => api.post<VerifyResult>(`${V1}/forecast-runs/${runId}/verify`),
  });

/** A backtest is computed on request and not stored. */
export const useBacktest = () =>
  useMutation({
    mutationFn: (input: BacktestRequest) => api.post<Backtest>(`${V1}/backtests`, input),
  });

