"""Evidence classes and the optimism notice (design 6.1, ADR 0008; I-E11).

Three evaluations answer three different questions. A result always names its class.
Only class A exists in the first slice. Classes B and C arrive in later milestones.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class EvidenceClass(StrEnum):
    A_STATISTICAL_ROLLING_ORIGIN = "A_statistical_rolling_origin"
    B_KNOWLEDGE_TIME_REPLAY = "B_knowledge_time_replay"
    C_PROSPECTIVE = "C_prospective"


@dataclass(frozen=True, slots=True)
class EvidenceNotice:
    code: str
    text: str


# L-E1: recorded_at is import time, not the time the retailer could have known a value.
NOTICE_L_E1 = EvidenceNotice(
    code="L-E1",
    text=(
        "Statistical rolling-origin evaluation on history as it is known today. Rows, coverage "
        "claims and corrections added later make the training data more complete than it was at "
        "the time, so these results are optimistic. They are not an estimate of production error."
    ),
)


@dataclass(frozen=True, slots=True)
class EvidenceHeader:
    evidence_class: EvidenceClass
    optimistic: bool
    notice: EvidenceNotice

    def as_dict(self) -> dict[str, object]:
        return {
            "evidence_class": self.evidence_class.value,
            "optimistic": self.optimistic,
            "notice": {"code": self.notice.code, "text": self.notice.text},
        }


# L-E2: class B is only as good as the record times it replays.
NOTICE_L_E2 = EvidenceNotice(
    code="L-E2",
    text=(
        "Knowledge-time replay: each origin used only the data recorded by the morning after it, "
        "and was scored on the data recorded by a week after its last target day. This is valid "
        "only if record times reflect when the data actually arrived. Origins whose history was "
        "mostly recorded later were left out and are counted."
    ),
)


def class_b_header() -> EvidenceHeader:
    return EvidenceHeader(EvidenceClass.B_KNOWLEDGE_TIME_REPLAY, False, NOTICE_L_E2)


def class_a_header() -> EvidenceHeader:
    return EvidenceHeader(EvidenceClass.A_STATISTICAL_ROLLING_ORIGIN, True, NOTICE_L_E1)
