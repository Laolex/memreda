"""Strata of a target day (design 6.3; I-E3, I-E4, I-E10).

Every target day is in exactly one stratum. Headline metrics use the two uncensored strata.
Missing actuals are counted and excluded, never scored as zero. Censored actuals are reported
separately: observed sales on a stockout day are only a lower bound on demand.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from memreda.forecasting.api import Censoring, InputStatus


class Stratum(StrEnum):
    UNCENSORED_CONFIRMED = "uncensored_confirmed"  # a stock count exists and none shows zero
    UNCENSORED_UNVERIFIED = "uncensored_unverified"  # no stock count that day
    CENSORED = "censored"  # a zero stock count that day
    MISSING = "missing"  # the actual is unknown


HEADLINE: frozenset[Stratum] = frozenset(
    {Stratum.UNCENSORED_CONFIRMED, Stratum.UNCENSORED_UNVERIFIED}
)


def stratum_of(status: InputStatus, censoring: Censoring) -> Stratum:
    """Precedence: an unknown actual cannot be scored at all, so ``missing`` comes first."""
    if status is InputStatus.MISSING:
        return Stratum.MISSING
    if censoring is Censoring.POSSIBLY_CENSORED:
        return Stratum.CENSORED
    if censoring is Censoring.NO_STOCKOUT_OBSERVED:
        return Stratum.UNCENSORED_CONFIRMED
    return Stratum.UNCENSORED_UNVERIFIED


@dataclass(frozen=True, slots=True)
class StratumCounts:
    uncensored_confirmed: int = 0
    uncensored_unverified: int = 0
    censored: int = 0
    missing: int = 0

    @property
    def total(self) -> int:
        return self.uncensored_confirmed + self.uncensored_unverified + self.censored + self.missing

    @property
    def headline(self) -> int:
        return self.uncensored_confirmed + self.uncensored_unverified

    def as_dict(self) -> dict[str, int]:
        return {
            "uncensored_confirmed": self.uncensored_confirmed,
            "uncensored_unverified": self.uncensored_unverified,
            "censored": self.censored,
            "missing": self.missing,
            "total": self.total,
        }


def count_strata(strata: Iterable[Stratum]) -> StratumCounts:
    tally = dict.fromkeys(Stratum, 0)
    for stratum in strata:
        tally[stratum] += 1
    return StratumCounts(
        tally[Stratum.UNCENSORED_CONFIRMED],
        tally[Stratum.UNCENSORED_UNVERIFIED],
        tally[Stratum.CENSORED],
        tally[Stratum.MISSING],
    )
