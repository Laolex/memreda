"""Replay comparison of a stored run with its recomputation (design 7.4, R13.6). Pure.

``verify`` recomputes a stored run at its stored knowledge time and compares the two records:

- ``match``: every hash agrees.
- ``match_within_tolerance``: the platform fingerprint differs, an output hash differs, and
  every number agrees within a relative ``1e-6`` (integers exactly); a different numeric
  library may round the sixth decimal differently.
- ``mismatch``: anything else, with the first differing field. The stored record is checked
  against its own ``run_sha256`` first, so a stored row changed after the write is a mismatch
  even when the recomputation agrees with the stored hashes. Inputs (``input_sha256``),
  outcomes, reason codes and the configuration are always compared exactly: a different
  input means the as-of read (I-D11) or the adapter changed, which no tolerance excuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from memreda.forecasting.domain.hashing import run_sha256
from memreda.forecasting.domain.quantiles import LEVEL_LABELS
from memreda.forecasting.domain.records import PointRecord, RunRecord, SeriesRecord, WindowRecord

RELATIVE_TOLERANCE = Decimal("0.000001")


class ReplayResult(StrEnum):
    MATCH = "match"
    MATCH_WITHIN_TOLERANCE = "match_within_tolerance"
    MISMATCH = "mismatch"


@dataclass(frozen=True, slots=True)
class Difference:
    field: str
    stored: str | None
    recomputed: str | None


@dataclass(frozen=True, slots=True)
class ReplayVerdict:
    result: ReplayResult
    platform_differs: bool
    series_compared: int
    first_difference: Difference | None = None


class _Mismatch(Exception):
    def __init__(self, field: str, stored: object, recomputed: object) -> None:
        super().__init__(field)
        self.difference = Difference(
            field,
            None if stored is None else str(stored),
            None if recomputed is None else str(recomputed),
        )


def _exact(field: str, stored: object, recomputed: object) -> None:
    if stored != recomputed:
        raise _Mismatch(field, stored, recomputed)


def _close(field: str, stored: Decimal, recomputed: Decimal, *, integral: bool) -> None:
    if stored == recomputed:
        return
    if integral:
        raise _Mismatch(field, stored, recomputed)
    scale = max(abs(stored), abs(recomputed))
    if abs(stored - recomputed) > RELATIVE_TOLERANCE * scale:
        raise _Mismatch(field, stored, recomputed)


def _points(
    prefix: str, a: tuple[PointRecord, ...], b: tuple[PointRecord, ...], discrete: bool
) -> None:
    _exact(f"{prefix}.points.count", len(a), len(b))
    for i, (p, q) in enumerate(zip(a, b, strict=True)):
        at = f"{prefix}.points[{i}]"
        _exact(f"{at}.target_date", p.target_date, q.target_date)
        _exact(f"{at}.horizon_step", p.horizon_step, q.horizon_step)
        for label, x, y in zip(LEVEL_LABELS, p.quantiles, q.quantiles, strict=True):
            _close(f"{at}.q{label}", x, y, integral=discrete)
        _close(f"{at}.mean_base_qty", p.mean_base_qty, q.mean_base_qty, integral=False)


def _windows(
    prefix: str, a: tuple[WindowRecord, ...], b: tuple[WindowRecord, ...], discrete: bool
) -> None:
    _exact(f"{prefix}.windows.count", len(a), len(b))
    for i, (w, v) in enumerate(zip(a, b, strict=True)):
        at = f"{prefix}.windows[{i}]"
        _exact(f"{at}.days", w.days, v.days)
        for label, x, y in zip(LEVEL_LABELS, w.quantiles, v.quantiles, strict=True):
            _close(f"{at}.q{label}", x, y, integral=discrete)
        _close(f"{at}.mean_base_qty", w.mean_base_qty, v.mean_base_qty, integral=False)


def _series(stored: SeriesRecord, again: SeriesRecord, platform_differs: bool) -> bool:
    """True when the series matched only within tolerance."""
    at = f"series[{stored.product_id}/{stored.role}]"
    _exact(f"{at}.outcome", stored.outcome, again.outcome)
    _exact(f"{at}.reason_code", stored.reason_code, again.reason_code)
    _exact(f"{at}.input_sha256", stored.input_sha256, again.input_sha256)
    _exact(f"{at}.model_id", stored.model_id, again.model_id)
    if stored.output_sha256 == again.output_sha256:
        return False
    if not platform_differs:
        raise _Mismatch(f"{at}.output_sha256", stored.output_sha256, again.output_sha256)
    _points(at, stored.points, again.points, stored.is_discrete)
    _windows(at, stored.windows, again.windows, stored.is_discrete)
    return True


def compare_runs(stored: RunRecord, recomputed: RunRecord) -> ReplayVerdict:
    """Compare a stored run with its recomputation at the same knowledge time."""
    platform_differs = dict(stored.platform) != dict(recomputed.platform)
    try:
        _exact("run_sha256", stored.run_sha256, run_sha256(stored))
        _exact("config_sha256", stored.config_sha256, recomputed.config_sha256)
        mine = {(s.product_id, s.role) for s in stored.series}
        theirs = {(s.product_id, s.role): s for s in recomputed.series}
        tolerated = False
        # Series in both first, in stored order: an outcome change explains a missing or extra
        # baseline better than the baseline itself does.
        for s in stored.series:
            again = theirs.get((s.product_id, s.role))
            if again is not None:
                tolerated |= _series(s, again, platform_differs)
        for s in stored.series:
            if (s.product_id, s.role) not in theirs:
                raise _Mismatch(f"series[{s.product_id}/{s.role}]", "present", None)
        for s in recomputed.series:
            if (s.product_id, s.role) not in mine:
                raise _Mismatch(f"series[{s.product_id}/{s.role}]", None, "present")
        if not tolerated:
            _exact("content_sha256", stored.content_sha256, recomputed.content_sha256)
    except _Mismatch as found:
        return ReplayVerdict(
            ReplayResult.MISMATCH, platform_differs, len(stored.series), found.difference
        )
    result = ReplayResult.MATCH_WITHIN_TOLERANCE if tolerated else ReplayResult.MATCH
    return ReplayVerdict(result, platform_differs, len(stored.series))
