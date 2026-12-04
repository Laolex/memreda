import { useState, type SubmitEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError } from "../api/client";
import {
  useBatch,
  useCommit,
  useCreateProfile,
  useMe,
  useProfiles,
  useReject,
  useRetract,
  useUnresolved,
  useUploadFile,
  useValidate,
} from "../api/hooks";
import { DATASET_KINDS, type BatchDetail, type CommitResult, type DatasetKind } from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import { IssueTable } from "../components/IssueTable";
import {
  Badge,
  DemoNotice,
  Empty,
  ErrorPanel,
  Hash,
  Loading,
  OriginBadge,
  PageHeader,
  QueryState,
  SectionTitle,
  StateBadge,
} from "../components/ui";
import { formatBytes, formatDecimal, formatInstant, formatKobo } from "../lib/format";
import { coverageBlockers, readProfile, type RunProfile } from "../lib/profile";
import { ResolveAlias } from "./ResolveAlias";

export function ImportPage() {
  const { batchId } = useParams();
  return (
    <div className="stack">
      <PageHeader eyebrow="Data Workspace" title="Data Import" lede="Upload a CSV export, map its columns with a versioned profile, review every rejected row, then commit. Nothing is committed until you decide." />
      {batchId ? <BatchWorkflow id={batchId} /> : <UploadStep />}
    </div>
  );
}

// ---------------------------------------------------------------- step 1: choose and upload

function UploadStep() {
  const me = useMe();
  const { store } = useStoreSelection();
  const [kind, setKind] = useState<DatasetKind>("sales_daily");
  const [profileId, setProfileId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [profileSaved, setProfileSaved] = useState(false);
  const profiles = useProfiles(kind);
  const upload = useUploadFile();
  const navigate = useNavigate();
  const limits = me.data?.ingestion_limits;
  const sizeLimit = limits?.max_file_bytes;
  const tooBig = file !== null && sizeLimit !== undefined && file.size > sizeLimit;
  const canUpload = !!store && !!profileId && file !== null && !tooBig && !upload.isPending;

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (!store || !file || !profileId) return;
    upload.mutate(
      { storeId: store.id, profileId, file },
      {
        onSuccess: (batch) => {
          void navigate(`/import/${batch.id}`);
        },
      },
    );
  }

  const duplicate =
    upload.error instanceof ApiError && upload.error.code === "duplicate_import"
      ? upload.error
      : null;

  return (
    <section className="card">
      <ol className="steps" aria-label="Import steps">
        <li className="current">1. Choose file</li>
        <li>2. Validate</li>
        <li>3. Review</li>
        <li>4. Commit or reject</li>
      </ol>
      {me.data?.data_origin === "demonstration" ? (
        <DemoNotice>
          Files you upload here are added to the demonstration tenant, next to the seeded data.
        </DemoNotice>
      ) : null}
      {!store ? (
        <Empty title="Create a store first">
          Imports belong to a store. Create one on the <Link to="/">Overview</Link>.
        </Empty>
      ) : (
        <form onSubmit={submit} className="stack">
          <p>
            Importing into store{" "}
            <strong>
              {store.code} · {store.name}
            </strong>{" "}
            <span className="muted">({store.timezone}; times without an offset use this zone)</span>
          </p>
          <fieldset>
            <legend>What kind of file is it?</legend>
            {DATASET_KINDS.map((d) => (
              <label key={d.kind} className="radio">
                <input
                  type="radio"
                  name="kind"
                  checked={kind === d.kind}
                  onChange={() => {
                    setKind(d.kind);
                    setProfileId("");
                  }}
                />
                <span>
                  <strong>{d.label}</strong>
                  <br />
                  <span className="muted">{d.help}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <div>
            <label htmlFor="profile">Mapping profile</label>
            <QueryState
              query={profiles}
              label="Loading profiles"
              isEmpty={(l) => l.length === 0}
              empty={
                <Empty title="No mapping profile for this kind of file yet">
                  A profile tells Memreda which column is the date, product and quantity, and how
                  dates and numbers are written. Nothing is guessed from the file. Create one
                  below.
                </Empty>
              }
            >
              {(list) => (
                <select
                  id="profile"
                  value={profileId}
                  onChange={(e) => {
                    setProfileId(e.target.value);
                  }}
                >
                  <option value="">Choose a profile…</option>
                  {list.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} (version {p.version})
                    </option>
                  ))}
                </select>
              )}
            </QueryState>
          </div>
          <div>
            <label htmlFor="file">CSV file</label>
            <input
              id="file"
              type="file"
              accept=".csv,text/csv,text/plain"
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                upload.reset();
              }}
            />
            {limits ? (
              <p className="muted">
                Up to {formatBytes(limits.max_file_bytes)} and {formatDecimal(String(limits.max_rows))}{" "}
                data rows per file. Split larger exports (for example by month).
              </p>
            ) : null}
            {tooBig ? (
              <p role="alert" className="bad-text">
                This file is {formatBytes(file.size)}, over the {formatBytes(sizeLimit)}{" "}
                limit.
              </p>
            ) : null}
          </div>
          <div>
            <button type="submit" disabled={!canUpload}>
              {upload.isPending ? "Uploading…" : "Upload file"}
            </button>
            <span className="muted">
              {" "}
              The original file is stored unchanged. Nothing is imported until you commit.
            </span>
          </div>
          {duplicate ? (
            <div className="panel panel-warn" role="alert">
              <strong>This exact file was already uploaded with this profile for this store.</strong>
              <p>
                It is {String(duplicate.extensions.existing_state)}.{" "}
                <Link to={`/import/${String(duplicate.extensions.existing_batch_id)}`}>
                  Open that upload
                </Link>{" "}
                instead of importing it twice.
              </p>
            </div>
          ) : upload.isError ? (
            <ErrorPanel error={upload.error} />
          ) : null}
        </form>
      )}
      {store ? (
        // A sibling of the upload form, never inside it: forms cannot be nested.
        <details open={profileSaved || profiles.data?.length === 0}>
          <summary>Create a mapping profile</summary>
          <CreateProfileForm
            key={kind}
            kind={kind}
            onCreated={(id) => {
              setProfileSaved(true);
              setProfileId(id); // the new profile is the one you just made: use it
            }}
          />
        </details>
      ) : null}
    </section>
  );
}

function CreateProfileForm({
  kind,
  onCreated,
}: {
  kind: DatasetKind;
  onCreated?: (profileId: string) => void;
}) {
  const [name, setName] = useState("");
  const [spec, setSpec] = useState(() => JSON.stringify(templateFor(kind), null, 2));
  const [parseError, setParseError] = useState<string | null>(null);
  const create = useCreateProfile();
  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        setParseError(null);
        try {
          create.mutate(
            { name, spec: JSON.parse(spec) as unknown },
            { onSuccess: (profile) => onCreated?.(profile.id) },
          );
        } catch (cause) {
          setParseError(cause instanceof Error ? cause.message : "Not valid JSON");
        }
      }}
    >
      <label>
        Profile name
        <input
          value={name}
          required
          maxLength={100}
          onChange={(e) => {
            setName(e.target.value);
          }}
        />
      </label>
      <label>
        Profile (JSON). Creating a profile with an existing name makes a new version.
        <textarea
          rows={14}
          value={spec}
          spellCheck={false}
          onChange={(e) => {
            setSpec(e.target.value);
          }}
        />
      </label>
      <button type="submit" disabled={create.isPending || name.trim() === ""}>
        {create.isPending ? "Saving…" : "Save profile"}
      </button>
      {parseError ? <p role="alert" className="bad-text">That is not valid JSON: {parseError}</p> : null}
      {create.isError ? <ErrorPanel error={create.error} /> : null}
      {create.isSuccess ? <p className="good-text">Profile saved as version {create.data.version}.</p> : null}
    </form>
  );
}

function templateFor(kind: DatasetKind): unknown {
  const common = {
    file: { encoding: "utf-8", delimiter: ",", header_row: 1 },
    number: { decimal_separator: ".", thousands_separator: "," },
    product_match: { by: "code", source_system: "my-pos" },
  };
  if (kind === "sales_daily") {
    return {
      dataset_kind: kind,
      ...common,
      columns: {
        business_date: { source_column: "Date" },
        product_ref: { source_column: "Item Code" },
        quantity: { source_column: "Qty" },
      },
      date_format: "%d/%m/%Y",
    };
  }
  if (kind === "sales_lines") {
    return {
      dataset_kind: kind,
      ...common,
      columns: {
        sold_at: { source_column: "Timestamp" },
        product_ref: { source_column: "Item Code" },
        quantity: { source_column: "Qty" },
      },
      line_id_columns: ["Receipt", "Line"],
      datetime_format: "%Y-%m-%d %H:%M:%S",
    };
  }
  return {
    dataset_kind: kind,
    ...common,
    columns: {
      business_date: { source_column: "Count Date" },
      product_ref: { source_column: "Item Code" },
      on_hand_quantity: { source_column: "On Hand" },
    },
    date_format: "%Y-%m-%d",
    snapshot_time_of_day: "21:00:00",
  };
}

// ---------------------------------------------------------------- steps 2-4: one batch

const STEPS = ["1. Choose file", "2. Validate", "3. Review", "4. Commit or reject"] as const;

function stepIndex(state: string): number {
  if (state === "uploaded") return 1;
  if (state === "validated") return 2;
  return 3; // committed, rejected, retracted, failed: the decision has been made
}

function BatchWorkflow({ id }: { id: string }) {
  const batch = useBatch(id);
  const [committed, setCommitted] = useState<CommitResult | null>(null);
  return (
    <QueryState query={batch} label="Loading upload">
      {(b) => (
        <>
          <section className="card">
            <ol className="steps" aria-label="Import steps">
              {STEPS.map((label, i) => (
                <li
                  key={label}
                  className={i === stepIndex(b.state) ? "current" : i < stepIndex(b.state) ? "done" : ""}
                  {...(i === stepIndex(b.state) ? { "aria-current": "step" as const } : {})}
                >
                  {label}
                </li>
              ))}
            </ol>
            <BatchHeader batch={b} />
          </section>
          {b.state === "uploaded" ? <ValidateStep batch={b} /> : null}
          {b.state === "validated" ? <ReviewStep batch={b} onCommitted={setCommitted} /> : null}
          {b.state === "failed" ? <FailedStep batch={b} /> : null}
          {b.state === "committed" ? <CommittedStep batch={b} result={committed} /> : null}
          {b.state === "retracted" || b.state === "rejected" ? <ClosedStep batch={b} /> : null}
        </>
      )}
    </QueryState>
  );
}

function BatchHeader({ batch }: { batch: BatchDetail }) {
  return (
    <dl className="facts">
      <dt>File</dt>
      <dd>
        {batch.original_filename ?? "(unnamed)"} <OriginBadge origin={batch.origin} />{" "}
        <StateBadge state={batch.state} />
      </dd>
      <dt>Kind and profile</dt>
      <dd>
        {batch.dataset_kind} · {batch.profile.name} v{batch.profile.version}
      </dd>
      <dt>Source file identity</dt>
      <dd>
        <Hash value={batch.source_file.content_sha256} />{" "}
        <span className="muted">({formatBytes(batch.source_file.byte_size)}, SHA-256)</span>
      </dd>
      <dt>Uploaded</dt>
      <dd>
        {formatInstant(batch.created_at)} by {batch.created_by}
      </dd>
    </dl>
  );
}

function ValidateStep({ batch }: { batch: BatchDetail }) {
  const validate = useValidate();
  const reject = useReject();
  const navigate = useNavigate();
  return (
    <section className="card stack">
      <SectionTitle>Validate the file</SectionTitle>
      <p>
        The file is stored. Validation reads every row and reports every problem; it does not
        import anything.
      </p>
      <div>
        <button
          type="button"
          disabled={validate.isPending}
          onClick={() => {
            validate.mutate(batch.id);
          }}
        >
          {validate.isPending ? "Validating…" : "Validate file"}
        </button>{" "}
        <button
          type="button"
          className="secondary"
          disabled={reject.isPending}
          onClick={() => {
            reject.mutate(batch.id, {
              onSuccess: () => {
                void navigate("/import");
              },
            });
          }}
        >
          Discard this upload
        </button>
      </div>
      {validate.isError ? <ErrorPanel error={validate.error} /> : null}
      {reject.isError ? <ErrorPanel error={reject.error} /> : null}
    </section>
  );
}

function FailedStep({ batch }: { batch: BatchDetail }) {
  const run = batch.latest_validation;
  return (
    <section className="card stack">
      <SectionTitle>This file could not be validated</SectionTitle>
      <p className="bad-text">
        The whole file is unusable, so no row can be imported. Failure code{" "}
        <code>{batch.failure_code}</code>.
      </p>
      {run ? <IssueTable batchId={batch.id} run={run.run_number} codesPresent={batch.failure_code ? [batch.failure_code] : []} /> : null}
      <p>
        Fix the file or the mapping profile, then <Link to="/import">upload it again</Link>. This
        failed attempt stays in the <Link to={`/history/${batch.id}`}>history</Link>.
      </p>
    </section>
  );
}

function ClosedStep({ batch }: { batch: BatchDetail }) {
  return (
    <section className="card stack">
      <SectionTitle>{batch.state === "retracted" ? "This batch was withdrawn" : "This upload was not committed"}</SectionTitle>
      {batch.retraction ? (
        <p>
          Withdrawn by {batch.retraction.retracted_by} at {formatInstant(batch.retraction.recorded_at)}:{" "}
          <em>{batch.retraction.reason}</em>. Its data no longer counts from that moment, but
          earlier points in time still show it.
        </p>
      ) : (
        <p>Nothing from this file was imported.</p>
      )}
      <Link to={`/history/${batch.id}`}>See the full history of this batch</Link>
    </section>
  );
}

// ---------------------------------------------------------------- review and decide

function ReviewStep({
  batch,
  onCommitted,
}: {
  batch: BatchDetail;
  onCommitted: (r: CommitResult) => void;
}) {
  const run = batch.latest_validation;
  const validate = useValidate();
  if (!run) return <Loading label="Loading validation result" />;
  const profile = readProfile(run.quality_profile);
  const codes = profile ? Object.keys(profile.issuesByCode).sort() : [];
  return (
    <>
      <section className="card stack" aria-labelledby="review">
        <SectionTitle
          aside={
            <button
              type="button"
              className="secondary"
              disabled={validate.isPending}
              onClick={() => {
                validate.mutate(batch.id);
              }}
            >
              {validate.isPending ? "Validating…" : "Validate again"}
            </button>
          }
        >
          <span id="review">Review validation run {run.run_number}</span>
        </SectionTitle>
        {validate.isError ? <ErrorPanel error={validate.error} /> : null}
        <div className="stats">
          <Stat label="Rows read" value={run.rows_total} />
          <Stat label="Will be imported" value={run.rows_accepted} tone="good" />
          <Stat label="Rejected (not imported)" value={run.rows_rejected} tone={run.rows_rejected ? "bad" : "neutral"} />
          <Stat label="Accepted with warnings" value={run.rows_with_warnings} tone={run.rows_with_warnings ? "warn" : "neutral"} />
        </div>
        {profile ? <ProfileFacts profile={profile} /> : null}
        <ResolveUnresolved batchId={batch.id} storeId={batch.store_id} />
      </section>

      <section className="card stack" aria-labelledby="issues">
        <SectionTitle>
          <span id="issues">Rejected rows and reasons</span>
        </SectionTitle>
        <p className="muted">
          Rejected rows are never changed or hidden: each one stays here with its exact value and
          the reason. Rows that are fine are imported; these are left out.
        </p>
        <IssueTable batchId={batch.id} run={run.run_number} codesPresent={codes} />
      </section>

      <DecisionPanel batch={batch} profile={profile} onCommitted={onCommitted} />
    </>
  );
}

function Stat({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: number;
  tone?: "neutral" | "good" | "bad" | "warn";
}) {
  return (
    <div className={`stat stat-${tone}`}>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

function ProfileFacts({ profile }: { profile: RunProfile }) {
  return (
    <dl className="facts compact">
      <dt>Dates in accepted rows</dt>
      <dd>
        {profile.businessDateMin && profile.businessDateMax
          ? `${profile.businessDateMin} to ${profile.businessDateMax}`
          : "none"}
      </dd>
      <dt>Distinct products</dt>
      <dd>{profile.distinctProducts}</dd>
      <dt>Total quantity (base units)</dt>
      <dd>{formatDecimal(profile.quantityBaseTotal)}</dd>
      {profile.rowsWithRevenue > 0 ? (
        <>
          <dt>Total revenue ({String(profile.rowsWithRevenue)} rows)</dt>
          <dd>{formatKobo(profile.revenueMinorTotal)}</dd>
        </>
      ) : null}
      <dt>Explicit zero rows</dt>
      <dd>{profile.zeroQuantityRows}</dd>
      {profile.duplicateKeyGroups > 0 ? (
        <>
          <dt>Duplicate groups</dt>
          <dd>
            {profile.duplicateKeyGroups} (every row in a group is rejected; none is chosen)
          </dd>
        </>
      ) : null}
      {profile.datesWithRejectedRows.length > 0 ? (
        <>
          <dt>Dates with rejected rows</dt>
          <dd>
            {profile.datesWithRejectedRows.join(", ")}{" "}
            <span className="muted">(these dates cannot be declared complete)</span>
          </dd>
        </>
      ) : null}
      {profile.rejectedRowsWithoutDate > 0 ? (
        <>
          <dt>Rejected rows without a readable date</dt>
          <dd>{profile.rejectedRowsWithoutDate}</dd>
        </>
      ) : null}
      {profile.blankLinesSkipped > 0 ? (
        <>
          <dt>Empty lines skipped</dt>
          <dd>{profile.blankLinesSkipped}</dd>
        </>
      ) : null}
    </dl>
  );
}

function ResolveUnresolved({ batchId, storeId }: { batchId: string; storeId: string }) {
  const unresolved = useUnresolved(storeId);
  const mine = (unresolved.data ?? []).filter(
    (u) => u.batch_ids.includes(batchId) && u.code === "unknown_product" && u.raw_value,
  );
  if (mine.length === 0) return null;
  return (
    <div className="panel panel-warn">
      <strong>
        {mine.length} product value{mine.length === 1 ? "" : "s"} in this file are not in the
        catalog
      </strong>
      <p className="muted">
        Choose the product each one means, add it as an alias, then validate again. Memreda does
        not guess matches.
      </p>
      {mine.map((u) => (
        <div key={u.raw_value ?? ""} className="resolve-row">
          <ResolveAlias value={u.raw_value ?? ""} batchId={batchId} />
          <span className="muted">
            {u.occurrences} row{u.occurrences === 1 ? "" : "s"}, first at line {u.first_line}
          </span>
        </div>
      ))}
    </div>
  );
}

function DecisionPanel({
  batch,
  profile,
  onCommitted,
}: {
  batch: BatchDetail;
  profile: RunProfile | null;
  onCommitted: (r: CommitResult) => void;
}) {
  const run = batch.latest_validation;
  const commit = useCommit(onCommitted);
  const reject = useReject();
  const navigate = useNavigate();
  const [understood, setUnderstood] = useState(false);
  const [claim, setClaim] = useState(false);
  const [start, setStart] = useState(profile?.businessDateMin ?? "");
  const [end, setEnd] = useState(profile?.businessDateMax ?? "");
  if (!run) return null;
  const rejected = run.rows_rejected;
  const accepted = run.rows_accepted;
  const isSales = batch.dataset_kind !== "inventory_snapshot";
  const blockers = claim && profile ? coverageBlockers(profile, start, end) : [];
  const partialOk = rejected === 0 || understood;
  const claimOk = !claim || (start !== "" && end !== "" && blockers.length === 0);
  const canCommit = accepted > 0 && partialOk && claimOk && !commit.isPending;

  return (
    <section className="card stack" aria-labelledby="decide">
      <SectionTitle>
        <span id="decide">Commit or reject</span>
      </SectionTitle>
      {accepted === 0 ? (
        <p className="bad-text">
          No row was accepted, so there is nothing to commit. Fix the file or the catalog and
          validate again, or discard this upload.
        </p>
      ) : (
        <p>
          Committing makes <strong>{accepted}</strong> observation{accepted === 1 ? "" : "s"}{" "}
          available as of now.
          {rejected > 0 ? (
            <>
              {" "}
              <strong>{rejected}</strong> rejected row{rejected === 1 ? "" : "s"} will be left out.
            </>
          ) : null}{" "}
          A committed batch is never edited; it can only be withdrawn later, with a reason.
        </p>
      )}
      {rejected > 0 && accepted > 0 ? (
        <label className="check">
          <input
            type="checkbox"
            checked={understood}
            onChange={(e) => {
              setUnderstood(e.target.checked);
            }}
          />
          I understand that {rejected} rejected row{rejected === 1 ? "" : "s"} will not be imported.
        </label>
      ) : null}
      {isSales && accepted > 0 ? (
        <fieldset>
          <legend>Completeness (optional)</legend>
          <label className="check">
            <input
              type="checkbox"
              checked={claim}
              onChange={(e) => {
                setClaim(e.target.checked);
              }}
            />
            This file reports <strong>every sale of every product</strong> for a range of dates.
          </label>
          <p className="muted">
            Only then can a day with no row be recorded as a <strong>true zero</strong>. Without
            this, a day with no row stays <strong>unknown</strong>, never zero.
          </p>
          {claim ? (
            <div className="inline-form">
              <label>
                From
                <input
                  type="date"
                  value={start}
                  onChange={(e) => {
                    setStart(e.target.value);
                  }}
                />
              </label>
              <label>
                To
                <input
                  type="date"
                  value={end}
                  onChange={(e) => {
                    setEnd(e.target.value);
                  }}
                />
              </label>
              {blockers.map((b) => (
                <p key={b} role="alert" className="bad-text">
                  {b}
                </p>
              ))}
            </div>
          ) : null}
        </fieldset>
      ) : null}
      <div>
        <button
          type="button"
          disabled={!canCommit}
          onClick={() => {
            commit.mutate({
              batchId: batch.id,
              validationRun: run.run_number,
              acceptPartial: rejected > 0,
              coverage: claim ? { start_date: start, end_date: end } : null,
            });
          }}
        >
          {commit.isPending ? "Committing…" : `Commit ${String(accepted)} observation${accepted === 1 ? "" : "s"}`}
        </button>{" "}
        <button
          type="button"
          className="secondary"
          disabled={reject.isPending}
          onClick={() => {
            reject.mutate(batch.id, {
              onSuccess: () => {
                void navigate(`/history/${batch.id}`);
              },
            });
          }}
        >
          Reject, import nothing
        </button>
      </div>
      {commit.isError ? <CommitError error={commit.error} /> : null}
      {reject.isError ? <ErrorPanel error={reject.error} /> : null}
    </section>
  );
}

const COMMIT_HINTS: Record<string, string> = {
  stale_validation_run:
    "The data changed since you reviewed it (for example an alias was added or another file was committed). Validate again and review the new result.",
  conflicts_with_committed:
    "Another committed batch now overlaps these rows. Validate again to see which rows conflict.",
  coverage_blocked_by_rejections:
    "A rejected row falls inside the dates you declared complete, so those dates cannot be called complete.",
  coverage_overlaps_other_data:
    "Another committed file already has sales on some of these dates, so this file is not the complete record for them.",
  coverage_overlap: "Another file already declared some of these dates complete.",
  partial_not_accepted: "Some rows were rejected; confirm that the rest should be imported.",
};

function CommitError({ error }: { error: unknown }) {
  const hint = error instanceof ApiError ? COMMIT_HINTS[error.code] : undefined;
  return (
    <>
      {hint ? <p className="warn-text">{hint}</p> : null}
      <ErrorPanel error={error} />
    </>
  );
}

// ---------------------------------------------------------------- committed

function CommittedStep({ batch, result }: { batch: BatchDetail; result: CommitResult | null }) {
  const run = batch.latest_validation;
  return (
    <section className="card stack">
      <SectionTitle>Committed</SectionTitle>
      <p className="good-text">
        {result?.observations_created ?? run?.rows_accepted ?? 0} observations were committed at{" "}
        {formatInstant(batch.committed_at)} by {batch.committed_by}.
      </p>
      {run && run.rows_rejected > 0 ? (
        <p>
          {run.rows_rejected} rejected rows were left out. They remain visible in the{" "}
          <Link to={`/history/${batch.id}`}>history of this batch</Link>.
        </p>
      ) : null}
      {result && result.coverage_record_id ? (
        <p>
          A completeness claim was recorded.{" "}
          {result.coverage_dates_without_rows.length > 0
            ? `${String(result.coverage_dates_without_rows.length)} claimed day(s) had no rows at all (${result.coverage_dates_without_rows.slice(0, 5).join(", ")}${result.coverage_dates_without_rows.length > 5 ? ", …" : ""}); they are now true zeros.`
            : "Every claimed day has at least one row."}
        </p>
      ) : (
        <p className="muted">
          No completeness claim was made: days without a row stay unknown, not zero.
        </p>
      )}
      <p>
        <Link to="/quality">See data quality</Link> · <Link to={`/history/${batch.id}`}>History of this batch</Link> ·{" "}
        <Link to="/import">Import another file</Link>
      </p>
      <RetractPanel batch={batch} />
    </section>
  );
}

function RetractPanel({ batch }: { batch: BatchDetail }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const retract = useRetract();
  const me = useMe();
  if (!open) {
    return (
      <div>
        <button
          type="button"
          className="secondary"
          onClick={() => {
            setOpen(true);
          }}
        >
          Withdraw this batch…
        </button>
      </div>
    );
  }
  return (
    <form
      className="panel panel-warn stack"
      onSubmit={(event) => {
        event.preventDefault();
        retract.mutate({ batchId: batch.id, reason });
      }}
    >
      <strong>Withdraw this committed batch</strong>
      <p>
        Its data stops counting from now. Nothing is deleted: the batch, its rows and this reason
        stay in the history, and anyone looking at an earlier point in time still sees it.
        {me.data?.data_origin === "demonstration" ? " (This is demonstration data.)" : ""}
      </p>
      <label>
        Reason (required, shown in the history)
        <textarea
          rows={3}
          value={reason}
          maxLength={2000}
          onChange={(e) => {
            setReason(e.target.value);
          }}
        />
      </label>
      <div>
        <button type="submit" disabled={reason.trim() === "" || retract.isPending}>
          {retract.isPending ? "Withdrawing…" : "Withdraw batch"}
        </button>{" "}
        <button
          type="button"
          className="secondary"
          onClick={() => {
            setOpen(false);
          }}
        >
          Cancel
        </button>
      </div>
      {retract.isError ? <ErrorPanel error={retract.error} /> : null}
      {retract.isSuccess ? <Badge tone="warn">Withdrawn</Badge> : null}
    </form>
  );
}
