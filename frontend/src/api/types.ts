import type { components } from "./schema";

type S = components["schemas"];

export type Me = S["MeOut"];
export type Store = S["StoreOut"];
export type Product = S["ProductOut"];
export type Conversion = S["ConversionOut"];
export type Alias = S["AliasOut"];
export type ProductTerms = S["ProductTermsPage"];
export type CatalogSummary = S["CatalogSummaryOut"];
export type CatalogFinding = S["CatalogFindingOut"];
export type Profile = S["ProfileListItem"];
export type ProfileFull = S["ProfileOut"];
export type BatchSummary = S["BatchSummaryOut"];
export type BatchDetail = S["BatchDetailOut"];
export type BatchPage = S["BatchListPage"];
export type BatchEvent = S["EventOut"];
export type RunOut = S["RunOut"];
export type IssuePage = S["IssuePage"];
export type Issue = S["IssueOut"];
export type IssueCode = S["IssueCodeOut"];
export type RawRow = S["RawRowOut"];
export type CommitResult = S["CommitOut"];
export type DailySalesPage = S["DailySalesPage"];
export type DailySalesEntry = S["DailySalesOut"];
export type DataQuality = S["DataQualityOut"];
export type ProductQuality = S["ProductQualityOut"];
export type UnresolvedReference = S["UnresolvedReferenceOut"];
export type PreviewRequest = S["PreviewIn"];
export type Preview = S["PreviewOut"];
export type PreviewSeries = S["SeriesOut"];
export type PreviewRole = S["RoleOut"];
export type PreviewDay = S["DayForecastOut"];
export type PreviewHistoryDay = S["HistoryDayOut"];
export type PreviewFlag = S["FlagOut"];
export type PreviewChainEntry = S["ChainEntryOut"];
export type RunHeader = S["RunHeaderOut"];
export type RunPage = S["RunPageOut"];
export type RunDetail = S["RunDetailOut"];
export type StoredSeriesSummary = S["StoredSeriesSummaryOut"];
export type StoredSeries = S["StoredSeriesOut"];
export type StoredPoint = S["StoredPointOut"];
export type VerifyResult = S["VerifyOut"];
export type ForecastRunRequest = S["ForecastRunIn"];
export type ForecastRunCreated = S["ForecastRunOut"];
export type BacktestRequest = S["BacktestIn"];
export type Backtest = S["BacktestOut"];

export type DatasetKind = "sales_daily" | "sales_lines" | "inventory_snapshot";
export const DATASET_KINDS: readonly { kind: DatasetKind; label: string; help: string }[] = [
  {
    kind: "sales_daily",
    label: "Daily sales totals",
    help: "One row per product per day (units sold that day).",
  },
  {
    kind: "sales_lines",
    label: "Receipt lines",
    help: "One row per sale line with a timestamp and a receipt or line id.",
  },
  {
    kind: "inventory_snapshot",
    label: "Stock counts",
    help: "On-hand quantity of a product at a count time (evidence of stockouts).",
  },
];
