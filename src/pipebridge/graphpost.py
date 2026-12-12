"""Interpret a complete GitHub needs snapshot for pipeline post actions."""

from collections.abc import Mapping, Sequence
from enum import Enum


class GraphOutcome(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    INELIGIBLE = "ineligible"


def aggregate_graph_outcome(
    dependencies: Mapping[str, Sequence[str]],
    results: Mapping[str, str],
) -> GraphOutcome:
    """Reduce a complete snapshot of jobs ordered before their dependents.

    Jobs use the default success gate, so a job is skipped exactly when
    at least one direct prerequisite did not succeed.
    """
    if not dependencies or results.keys() != dependencies.keys():
        return GraphOutcome.INELIGIBLE
    completed = set()
    for job, prerequisites in dependencies.items():
        result = results[job]
        if (result not in {"success", "failure", "skipped"}
                or not completed.issuperset(prerequisites)):
            return GraphOutcome.INELIGIBLE
        blocked = any(results[prerequisite] != "success" for prerequisite in prerequisites)
        if (result == "skipped") != blocked:
            return GraphOutcome.INELIGIBLE
        completed.add(job)
    return GraphOutcome.FAILURE if "failure" in results.values() else GraphOutcome.SUCCESS
