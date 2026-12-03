"""SQL adapter for ``ForecastRunRepository`` (SQLAlchemy Core, PostgreSQL; task 18).

Every query is tenant-scoped in SQL as well as by Row-Level Security. Rows are only inserted;
the app role has no UPDATE or DELETE privilege and the append-only trigger rejects them anyway.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Connection, insert, select
from sqlalchemy.exc import IntegrityError

from memreda.forecasting.domain.policy import AttemptStatus, ChainEntry
from memreda.forecasting.domain.records import (
    PointRecord,
    RunAlreadyExists,
    RunRecord,
    SeriesRecord,
    WindowRecord,
)
from memreda.forecasting.persistence.tables import (
    LEVEL_COLUMNS,
    forecast_point,
    forecast_run,
    forecast_series,
    forecast_window,
)

_RUN_FIELDS = (
    "id", "store_id", "client_request_id", "origin_date", "horizon_days", "as_of",
    "generated_at", "requested_by", "actor_kind", "policy_id", "policy_version", "config",
    "config_sha256", "seed", "code_version", "lock_sha256", "platform", "status",
    "series_requested", "series_produced", "data_origin", "request_sha256", "content_sha256",
    "run_sha256",
)  # fmt: skip
_SERIES_FIELDS = (
    "id", "product_id", "role", "outcome", "reason_code", "reason_detail", "exposure",
    "degraded", "requested_model", "model_id", "model_version", "model_params", "base_unit",
    "is_discrete", "series_class", "data_summary", "input_sha256", "series_seed",
    "output_sha256", "windows_unavailable_reason",
)  # fmt: skip
CLIENT_REQUEST_CONSTRAINT = "uq_forecast_run_client_request"


def _chain_json(chain: tuple[ChainEntry, ...]) -> list[dict[str, Any]]:
    return [entry.as_dict() for entry in chain]


def _chain(value: list[dict[str, Any]]) -> tuple[ChainEntry, ...]:
    return tuple(
        ChainEntry(e["model_id"], e["version"], AttemptStatus(e["status"]), tuple(e["reasons"]))
        for e in value
    )


def _quantile_values(quantiles: tuple[Any, ...]) -> dict[str, Any]:
    if len(quantiles) != len(LEVEL_COLUMNS):
        raise ValueError("nine quantiles (q9-v1) are required")
    return dict(zip(LEVEL_COLUMNS, quantiles, strict=True))


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


class SqlForecastRunRepository:
    def __init__(self, conn: Connection, tenant_id: UUID) -> None:
        self._conn = conn
        self._t = tenant_id

    # ---------------------------------------------------------------- write
    def insert_run(self, run: RunRecord) -> None:
        """Validate the whole record (policy, ordered chains, counts), then write it. The
        database checks the same rules again; completeness at commit."""
        run.validate()
        self._write_unchecked(run)

    def _write_unchecked(self, run: RunRecord) -> None:
        """The SQL writes alone. Tests call it to show the database refuses what Python would
        have refused first; production code always goes through ``insert_run``."""
        values = {f: getattr(run, f) for f in _RUN_FIELDS}
        values |= {"tenant_id": self._t, "quantile_grid": "q9-v1", "run_flags": list(run.run_flags)}
        try:
            with self._conn.begin_nested():
                self._conn.execute(insert(forecast_run).values(**values))
        except IntegrityError as exc:
            if _constraint(exc) == CLIENT_REQUEST_CONSTRAINT:
                raise RunAlreadyExists(run.client_request_id) from exc
            raise
        shape = {
            "tenant_id": self._t,
            "run_id": run.id,
            "store_id": run.store_id,
            "origin_date": run.origin_date,
            "horizon_days": run.horizon_days,
        }
        series_rows, point_rows, window_rows = [], [], []
        for position, s in enumerate(run.series):
            series_rows.append(
                {f: getattr(s, f) for f in _SERIES_FIELDS}
                | shape
                | {
                    "position": position,
                    "contributing_conditions": list(s.contributing_conditions),
                    "fallback_chain": _chain_json(s.fallback_chain),
                    "quality_flags": list(s.quality_flags),
                    "input_format": "fcast-input-v1",
                    "input_batch_ids": list(s.input_batch_ids),
                    "value_kind": "estimated",
                }
            )
            point_rows += [
                {
                    "forecast_id": s.id,
                    "tenant_id": self._t,
                    "target_date": p.target_date,
                    "horizon_step": p.horizon_step,
                    "is_discrete": s.is_discrete,
                    "origin_date": run.origin_date,
                    "horizon_days": run.horizon_days,
                    "mean_base_qty": p.mean_base_qty,
                    "distribution_spec": p.distribution_spec,
                    **_quantile_values(p.quantiles),
                }
                for p in s.points
            ]
            window_rows += [
                {
                    "forecast_id": s.id,
                    "tenant_id": self._t,
                    "window_days": w.days,
                    "is_discrete": s.is_discrete,
                    "horizon_days": run.horizon_days,
                    "mean_base_qty": w.mean_base_qty,
                    "window_method": w.method,
                    "mc_paths": w.mc_paths,
                    "dependence": w.dependence,
                    "unsupported_levels": list(w.unsupported_levels),
                    **_quantile_values(w.quantiles),
                }
                for w in s.windows
            ]
        for table, rows in (
            (forecast_series, series_rows),
            (forecast_point, point_rows),
            (forecast_window, window_rows),
        ):
            if rows:
                self._conn.execute(insert(table), rows)

    # ---------------------------------------------------------------- read
    def get_run(self, run_id: UUID) -> RunRecord | None:
        return self._load(forecast_run.c.id == run_id)

    def find_run_by_client_request(self, client_request_id: UUID) -> RunRecord | None:
        return self._load(forecast_run.c.client_request_id == client_request_id)

    def _load(self, condition: Any) -> RunRecord | None:
        row = (
            self._conn.execute(
                select(forecast_run).where(forecast_run.c.tenant_id == self._t, condition)
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        s, p, w = forecast_series.c, forecast_point.c, forecast_window.c
        series_rows = (
            self._conn.execute(
                select(forecast_series)
                .where(s.tenant_id == self._t, s.run_id == row["id"])
                .order_by(s.position)
            )
            .mappings()
            .all()
        )
        ids = [r["id"] for r in series_rows]
        points: dict[UUID, list[PointRecord]] = {i: [] for i in ids}
        windows: dict[UUID, list[WindowRecord]] = {i: [] for i in ids}
        if ids:
            for r in self._conn.execute(
                select(forecast_point)
                .where(p.tenant_id == self._t, p.forecast_id.in_(ids))
                .order_by(p.forecast_id, p.target_date)
            ).mappings():
                points[r["forecast_id"]].append(
                    PointRecord(
                        r["target_date"],
                        r["horizon_step"],
                        tuple(r[q] for q in LEVEL_COLUMNS),
                        r["mean_base_qty"],
                        r["distribution_spec"],
                    )
                )
            for r in self._conn.execute(
                select(forecast_window)
                .where(w.tenant_id == self._t, w.forecast_id.in_(ids))
                .order_by(w.forecast_id, w.window_days)
            ).mappings():
                windows[r["forecast_id"]].append(
                    WindowRecord(
                        r["window_days"],
                        tuple(r[q] for q in LEVEL_COLUMNS),
                        r["mean_base_qty"],
                        r["window_method"],
                        r["mc_paths"],
                        r["dependence"],
                        tuple(r["unsupported_levels"]),
                    )
                )
        series = tuple(
            SeriesRecord(
                **{f: r[f] for f in _SERIES_FIELDS},
                contributing_conditions=tuple(r["contributing_conditions"]),
                fallback_chain=_chain(r["fallback_chain"]),
                quality_flags=tuple(r["quality_flags"]),
                input_batch_ids=tuple(r["input_batch_ids"]),
                points=tuple(points[r["id"]]),
                windows=tuple(windows[r["id"]]),
            )
            for r in series_rows
        )
        return RunRecord(
            **{f: row[f] for f in _RUN_FIELDS},
            run_flags=tuple(row["run_flags"]),
            series=series,
        )
