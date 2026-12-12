import pytest

from pipebridge.graphpost import GraphOutcome, aggregate_graph_outcome


@pytest.mark.parametrize(
    ("expected", "results", "outcome"),
    [
        ({"left": [], "right": []}, {"right": "success", "left": "success"}, GraphOutcome.SUCCESS),
        ({"left": [], "right": []}, {"left": "failure", "right": "success"}, GraphOutcome.FAILURE),
        ({"left": [], "tail": ["left"]}, {"left": "failure", "tail": "skipped"}, GraphOutcome.FAILURE),
        ({"left": [], "right": []}, {"left": "skipped", "right": "success"}, GraphOutcome.INELIGIBLE),
        ({"left": []}, {"left": "skipped"}, GraphOutcome.INELIGIBLE),
        ({"left": [], "right": []}, {"left": "failure", "right": "cancelled"}, GraphOutcome.INELIGIBLE),
        ({"left": []}, {"left": "pending"}, GraphOutcome.INELIGIBLE),
        ({"left": [], "right": []}, {"left": "failure"}, GraphOutcome.INELIGIBLE),
        ({"left": []}, {"left": "success", "right": "success"}, GraphOutcome.INELIGIBLE),
        ({"left": ["left"]}, {"left": "success"}, GraphOutcome.INELIGIBLE),
        ({}, {}, GraphOutcome.INELIGIBLE),
        ({"left": [], "right": []}, {"left": "failure", "right": "skipped"}, GraphOutcome.INELIGIBLE),
        ({"left": [], "tail": ["left"]}, {"left": "failure", "tail": "success"}, GraphOutcome.INELIGIBLE),
        ({"left": [], "tail": ["left"], "end": ["tail"]},
         {"left": "failure", "tail": "skipped", "end": "skipped"}, GraphOutcome.FAILURE),
    ],
)
def test_graph_outcome(expected, results, outcome):
    assert aggregate_graph_outcome(expected, results) is outcome
