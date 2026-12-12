"""Interpret a complete GitHub needs snapshot for pipeline post actions."""

from collections.abc import Collection, Mapping
from enum import Enum


class GraphOutcome(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    INELIGIBLE = "ineligible"


def aggregate_graph_outcome(
    expected_jobs: Collection[str],
    results: Mapping[str, str],
) -> GraphOutcome:
    """Reduce the direct dependencies of a future graph finalizer.

    Every executable job must be a direct dependency of the finalizer.
    A skip after failure can represent an unentered downstream stage.
    Without a failure, skipped jobs require a separate eligibility contract.
    """
    expected = set(expected_jobs)
    if not expected or len(expected) != len(expected_jobs) or results.keys() != expected:
        return GraphOutcome.INELIGIBLE

    observed = set(results.values())
    if not observed <= {"success", "failure", "skipped"}:
        return GraphOutcome.INELIGIBLE
    if "failure" in observed:
        return GraphOutcome.FAILURE
    if observed == {"success"}:
        return GraphOutcome.SUCCESS
    return GraphOutcome.INELIGIBLE
