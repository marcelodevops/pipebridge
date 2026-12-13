import json

import pytest

from pipebridge.cli import main


@pytest.mark.parametrize(("url", "rules", "expected"), [
    ("https://api.github.com/repos/demo/service/environments/deploy%2Fprod", "valid", 0),
    ("https://api.github.com/repos/other/service/environments/deploy%2Fprod", "valid", 2),
    ("https://example.com/repos/demo/service/environments/deploy%2Fprod", "valid", 2),
    ("https://api.github.com/repos/demo/service/environments/deploy%2Fprod", "missing", 2),
    ("https://api.github.com/repos/demo/service/environments/deploy%2Fprod", "self-review", 2),
    ("https://api.github.com/repos/demo/service/environments/deploy%2Fprod", "invalid-id", 2),
])
def test_inspect_approval_environment_is_offline_and_review_only(tmp_path, capsys, url, rules, expected):
    rule = {
        "type": "required_reviewers",
        "prevent_self_review": rules != "self-review",
        "reviewers": [{"type": "User", "reviewer": {
            "id": True if rules == "invalid-id" else 42,
            "login": "PRIVATE_REVIEWER",
        }}],
    }
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({
        "url": url,
        "name": "deploy/prod",
        "protection_rules": [] if rules == "missing" else [rule],
    }))
    assert main(["inspect-approval-environment", str(path), "--repository", "demo/service",
                 "--environment", "deploy/prod"]) == expected
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["reviewer_policy"] == ("present_in_snapshot" if expected == 0 else "unconfirmed")
    assert result["workflow_enablement"] is False
    assert bool(result["blockers"]) == bool(expected)
    assert "administrator bypass" in result["not_checked"]
    assert "PRIVATE_REVIEWER" not in output
    assert list(tmp_path.iterdir()) == [path]
