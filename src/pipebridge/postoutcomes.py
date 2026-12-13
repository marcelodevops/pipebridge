"""Stage-local post evaluation for the bounded success/failure contract."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from .postactions import ORDER, PostSection, PostStep


class Outcome(str, Enum):
    SKIPPED = "skipped"
    SUCCESS = "success"
    FAILURE = "failure"


@dataclass(frozen=True)
class ConditionOutcome:
    kind: str
    outcome: Outcome


@dataclass(frozen=True)
class StageOutcome:
    body: Outcome
    conditions: tuple[ConditionOutcome, ...]
    post: Outcome
    final: Outcome

    @property
    def entered(self) -> bool:
        return self.body is not Outcome.SKIPPED


def evaluate_stage_post(
    section: PostSection,
    body: Outcome,
    run_step: Callable[[PostStep], Outcome],
) -> StageOutcome:
    """Evaluate declared stage conditions once, in Jenkins condition order.

    The caller supplies the separately observed body outcome and executes each
    selected step. A skipped body denotes a stage that was never entered.
    Runner cancellation and infrastructure errors are outside this contract.
    """
    declared = {condition.kind: condition for condition in section.conditions}
    if (section.owner is None or section.issue is not None or not declared
            or len(declared) != len(section.conditions)
            or any(kind not in ORDER or not condition.steps
                   for kind, condition in declared.items())):
        raise ValueError("expected a valid bounded stage post section")
    if not isinstance(body, Outcome):
        raise ValueError("invalid stage body outcome")

    effective = body
    post = Outcome.SKIPPED
    results = []
    for kind in ORDER:
        if kind not in declared:
            continue
        condition = Outcome.SKIPPED
        if body is not Outcome.SKIPPED and (
            kind in ("always", "cleanup") or kind == effective.value
            or (kind == "unsuccessful" and effective is Outcome.FAILURE)
        ):
            condition = Outcome.SUCCESS
            for step in declared[kind].steps:
                result = run_step(step)
                if result is Outcome.FAILURE:
                    condition = effective = Outcome.FAILURE
                    break
                if result is not Outcome.SUCCESS:
                    raise ValueError("a selected post step must succeed or fail")
            if post is not Outcome.FAILURE:
                post = condition
        results.append(ConditionOutcome(kind, condition))

    return StageOutcome(body, tuple(results), post, effective)
