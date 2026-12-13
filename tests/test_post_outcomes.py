import pytest

from pipebridge.analysis import analyze_source
from pipebridge.postoutcomes import Outcome, evaluate_stage_post
from tests.test_post_inventory import source

S, F, K = Outcome.SUCCESS, Outcome.FAILURE, Outcome.SKIPPED


def section(body):
    result = analyze_source(source(body, stage=True))
    assert result.conversion_blocked
    post, = result.post_sections
    return post


@pytest.mark.parametrize("body,steps,conditions,post,final", [
    (S, [S, S, S], [S, K, S, S], S, S),
    (F, [S, S, S], [S, S, K, S], S, F),
    (S, [F, S, S], [F, S, K, S], F, F),
    (S, [S, F, S], [S, K, F, S], F, F),
    (S, [S, S, F], [S, K, S, F], F, F),
    (K, [], [K, K, K, K], K, K),
])
def test_stage_outcomes(body, steps, conditions, post, final):
    parsed = section("cleanup { echo 'c' }; success { echo 's' }; "
                     "failure { echo 'f' }; always { echo 'a' }")
    remaining = iter(steps)
    actual = evaluate_stage_post(parsed, body, lambda _: next(remaining))
    assert list(remaining) == []
    assert actual.entered == (body is not K)
    assert actual.body is body
    assert [item.kind for item in actual.conditions] == ["always", "failure", "success", "cleanup"]
    assert [item.outcome for item in actual.conditions] == conditions
    assert actual.post is post
    assert actual.final is final


def test_condition_stops_at_first_failure_and_cleanup_still_runs():
    parsed = section("always { sh 'first'; echo 'not reached' }; cleanup { echo 'cleanup' }")
    visited = []

    def run(step):
        visited.append(step.kind)
        return F if step.kind == "sh" else S

    assert evaluate_stage_post(parsed, S, run).final is F
    assert visited == ["sh", "echo"]


def test_no_matching_condition_has_skipped_post_and_preserves_body_result():
    assert evaluate_stage_post(section("failure { echo 'x' }"), S, lambda _: pytest.fail()).post is K


def test_unexpected_runner_result_and_invalid_section_fail_closed():
    with pytest.raises(ValueError, match="selected post step"):
        evaluate_stage_post(section("always { echo 'x' }"), S, lambda _: K)
    with pytest.raises(ValueError, match="valid bounded stage"):
        evaluate_stage_post(section("changed { echo 'x' }"), S, lambda _: pytest.fail())


@pytest.mark.parametrize(("success_step", "expected"), [(S, K), (F, S)])
def test_unsuccessful_sees_failure_in_success_condition(success_step, expected):
    parsed = section("unsuccessful { echo 'notify' }; cleanup { echo 'cleanup' }; success { sh 'check' }")
    result = evaluate_stage_post(parsed, S, lambda step: success_step if step.kind == "sh" else S)
    assert [(item.kind, item.outcome) for item in result.conditions] == [
        ("success", success_step), ("unsuccessful", expected), ("cleanup", S),
    ]
    assert result.final is success_step
