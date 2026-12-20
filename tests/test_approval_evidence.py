import hashlib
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
    assert result["snapshot_sha256"] == {"environment": hashlib.sha256(path.read_bytes()).hexdigest()}
    assert "administrator bypass" in result["not_checked"]
    assert "PRIVATE_REVIEWER" not in output
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(("selected", "count", "extra", "kind", "name", "expected"), [
    (True, 1, False, "branch", "release/prod", 0),
    (False, 1, False, "branch", "release/prod", 2),
    (True, 2, False, "branch", "release/prod", 2),
    (True, 1, True, "branch", "release/prod", 2),
    (True, 1, False, "tag", "release/prod", 2),
    (True, 1, False, "branch", "release/*", 2),
    (True, 1, False, None, "release/prod", 2),
])
def test_inspect_approval_environment_checks_exact_branch_snapshot(
    tmp_path, capsys, selected, count, extra, kind, name, expected,
):
    environment = tmp_path / "environment.json"
    environment.write_text(json.dumps({
        "url": "https://api.github.com/repos/demo/service/environments/production",
        "name": "production",
        "protection_rules": [{
            "type": "required_reviewers", "prevent_self_review": True,
            "reviewers": [{"type": "Team", "reviewer": {"id": 42}}],
        }],
        "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": selected},
    }))
    branches = tmp_path / "branches.json"
    policies = [{"name": name, "type": kind}]
    if extra:
        policies.append({"name": "main", "type": "branch"})
    branches.write_bytes(json.dumps({"total_count": count, "branch_policies": policies}).encode() + b"\r\n")
    args = ["inspect-approval-environment", str(environment), "--repository", "demo/service",
            "--environment", "production", "--branch", "release/prod"]
    assert main(args) == 1
    capsys.readouterr()
    assert main([*args, "--branch-policies", str(branches)]) == expected
    report = json.loads(capsys.readouterr().out)
    assert report["snapshot_sha256"] == {
        "environment": hashlib.sha256(environment.read_bytes()).hexdigest(),
        "branch_policies": hashlib.sha256(branches.read_bytes()).hexdigest(),
    }
    assert report["reviewer_policy"] == "present_in_snapshot"
    assert report["deployment_branch"]["policy"] == (
        "exact_match_in_snapshots" if expected == 0 else "unconfirmed"
    )
    assert report["workflow_enablement"] is False


@pytest.mark.parametrize(("expected_ids", "saved_ids", "exit_code"), [
    (["Team:42", "User:42"], [("User", 42), ("Team", 42)], 0),
    (["User:42"], [("Team", 42)], 2),
    (["User:42"], [("User", 42), ("Team", 42)], 2),
    (["User:42"], [("User", 42), ("User", 42)], 2),
    (["User:42", "User:42"], [("User", 42)], 1),
])
def test_inspect_approval_environment_matches_typed_reviewer_ids(
    tmp_path, capsys, expected_ids, saved_ids, exit_code,
):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({
        "url": "https://api.github.com/repos/demo/service/environments/production",
        "name": "production",
        "protection_rules": [{
            "type": "required_reviewers",
            "prevent_self_review": True,
            "reviewers": [{"type": kind, "reviewer": {"id": identity}} for kind, identity in saved_ids],
        }],
    }))
    args = ["inspect-approval-environment", str(path), "--repository", "demo/service",
            "--environment", "production"]
    for reviewer in expected_ids:
        args.extend(["--reviewer", reviewer])
    assert main(args) == exit_code
    output = capsys.readouterr().out
    if exit_code != 1:
        report = json.loads(output)
        assert report["reviewer_identity_match"] == (
            "exact_match_in_snapshot" if exit_code == 0 else "unconfirmed"
        )
        assert "reviewer authorization" in report["not_checked"]
        assert report["workflow_enablement"] is False
        assert "42" not in json.dumps({key: value for key, value in report.items() if key != "snapshot_sha256"})


@pytest.mark.parametrize(("snapshot_name", "ambiguous_json"), [
    ("environment.json", '"prevent_self_review": false, "prevent_self_review": true'),
    ("branches.json", '"type": "tag", "type": "branch"'),
    ("branches.json", '"id": NaN'),
])
def test_approval_inspector_rejects_ambiguous_json(tmp_path, capsys, snapshot_name, ambiguous_json):
    environment = tmp_path / "environment.json"
    branches = tmp_path / "branches.json"
    environment.write_text('{"protection_rules": [{"prevent_self_review": true}]}')
    branches.write_text('{"branch_policies": [{"type": "branch"}]}')
    (tmp_path / snapshot_name).write_text('{"nested": [{' + ambiguous_json + '}]}')

    assert main(["inspect-approval-environment", str(environment), "--repository", "demo/service",
                 "--environment", "production", "--branch", "main",
                 "--branch-policies", str(branches)]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "valid JSON with unique object members" in captured.err
    assert ambiguous_json not in captured.err


@pytest.mark.parametrize(("directive", "line", "expected"), [
    ("input { message 'PRIVATE' }", 5, 0),
    ("input { message 'PRIVATE' }", 4, 2),
    ("input { message 'PRIVATE'; submitter 'alice' }", 5, 2),
    ("input { message 'PRIVATE' }; input { message 'other' }", 5, 2),
])
def test_approval_inspection_identifies_source_directive(tmp_path, capsys, directive, line, expected):
    source = f"""pipeline {{
    agent any
    stages {{
        stage('Deploy') {{
            {directive}
            steps {{ echo 'deploy' }}
        }}
    }}
}}
"""
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text(source)
    snapshot = tmp_path / "environment.json"
    snapshot.write_text(json.dumps({
        "url": "https://api.github.com/repos/demo/service/environments/production",
        "name": "production",
        "protection_rules": [{
            "type": "required_reviewers", "prevent_self_review": True,
            "reviewers": [{"type": "User", "reviewer": {"id": 42}}],
        }],
    }))
    assert main(["inspect-approval-environment", str(snapshot),
                 "--repository", "demo/service", "--environment", "production",
                 "--jenkinsfile", str(jenkinsfile), "--input-line", str(line)]) == expected
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["source_approval"]["source_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert report["source_approval"]["status"] == (
        "parameterless_input_identified" if expected == 0 else "unconfirmed"
    )
    assert bool(report["blockers"]) == bool(expected)
    assert report["workflow_enablement"] is False
    assert "PRIVATE" not in output


def test_documented_approval_example_matches_evidence_and_preserves_blocker(tmp_path, capsys):
    from pathlib import Path

    import yaml

    example = Path(__file__).resolve().parents[1] / "examples" / "approval-evidence"
    source = example / "Jenkinsfile"
    args = [
        "inspect-approval-environment", str(example / "environment.json"),
        "--repository", "example-org/example-app", "--environment", "production",
        "--reviewer", "User:101", "--reviewer", "Team:202",
        "--branch", "main", "--branch-policies", str(example / "branches.json"),
        "--jenkinsfile", str(source), "--input-line", "5",
    ]
    assert main(args) == 0
    evidence = json.loads(capsys.readouterr().out)
    assert evidence["reviewer_identity_match"] == "exact_match_in_snapshot"
    assert evidence["deployment_branch"]["policy"] == "exact_match_in_snapshots"
    assert evidence["source_approval"]["status"] == "parameterless_input_identified"
    assert evidence["workflow_enablement"] is False

    args[args.index("--branch") + 1] = "develop"
    assert main(args) == 2
    mismatch = json.loads(capsys.readouterr().out)
    assert mismatch["deployment_branch"]["policy"] == "unconfirmed"

    assert main(["convert", str(source), "--output", str(tmp_path)]) == 2
    report = json.loads((tmp_path / "migration-report.json").read_text())
    assert any(finding["code"] == "PB-INPUT" for finding in report["findings"])
    jobs = yaml.safe_load((tmp_path / "workflow.yml").read_text())["jobs"]
    assert jobs and all(job["if"] is False for job in jobs.values())


@pytest.mark.parametrize(("setting", "expected"), [
    ({"can_admins_bypass": False}, 0),
    ({"can_admins_bypass": True}, 2),
    ({}, 2),
    ({"can_admins_bypass": 0}, 2),
])
def test_approval_inspector_requires_explicit_disabled_admin_bypass(tmp_path, capsys, setting, expected):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({
        "url": "https://api.github.com/repos/demo/service/environments/production",
        "name": "production",
        "protection_rules": [{
            "type": "required_reviewers",
            "prevent_self_review": True,
            "reviewers": [{"type": "User", "reviewer": {"id": 42}}],
        }],
        **setting,
    }))
    assert main(["inspect-approval-environment", str(path), "--repository", "demo/service",
                 "--environment", "production", "--require-no-admin-bypass"]) == expected
    report = json.loads(capsys.readouterr().out)
    assert report["administrator_bypass"] == ("disabled_in_snapshot" if expected == 0 else "unconfirmed")
    assert report["workflow_enablement"] is False


@pytest.mark.parametrize(("identity", "expected"), [
    ({"id": 123}, 0),
    ({"id": 456}, 2),
    ({}, 2),
    ({"id": "123"}, 2),
])
def test_approval_inspector_matches_expected_environment_id(tmp_path, capsys, identity, expected):
    snapshot = tmp_path / "environment.json"
    snapshot.write_text(json.dumps({
        "url": "https://api.github.com/repos/demo/service/environments/production",
        "name": "production",
        "protection_rules": [{
            "type": "required_reviewers",
            "prevent_self_review": True,
            "reviewers": [{"type": "User", "reviewer": {"id": 42}}],
        }],
        **identity,
    }))
    assert main(["inspect-approval-environment", str(snapshot),
                 "--repository", "demo/service", "--environment", "production",
                 "--environment-id", "123", "--reviewer", "User:42"]) == expected
    report = json.loads(capsys.readouterr().out)
    status = "exact_match_in_snapshot" if expected == 0 else "unconfirmed"
    assert report["environment_identity"] == status
    assert report["reviewer_identity_match"] == status
    assert report["workflow_enablement"] is False


@pytest.mark.parametrize(("state", "user", "environment", "attempt", "expected"), [
    ("approved", 42, 123, 1, True),
    ("approved", 7, 123, 1, False),
    ("approved", 42, 456, 1, False),
    ("approved", 42, 123, 2, False),
    ("rejected", 42, 123, 1, False),
])
def test_saved_approval_record_binding(state, user, environment, attempt, expected):
    from pipebridge.approvalevidence import approved_review_matches

    history = [{"state": state, "user": {"id": user}, "environments": [{"id": environment}]}]
    assert approved_review_matches(history, 123, {7, 42}, 7, attempt) is expected
    assert not approved_review_matches(history * 2, 123, {7, 42}, 7, attempt)


def test_disabled_approval_preview_binds_source_and_never_enables_jobs(tmp_path, capsys):
    from pathlib import Path

    import yaml

    example = Path(__file__).resolve().parents[1] / "examples" / "approval-evidence"
    source = example / "Jenkinsfile"
    snapshot = json.loads((example / "environment.json").read_text())
    snapshot.update(id=100, can_admins_bypass=False)
    snapshot["protection_rules"][0]["reviewers"].pop()
    environment = tmp_path / "environment.json"
    environment.write_text(json.dumps(snapshot))
    args = [
        "inspect-approval-environment", str(environment),
        "--repository", "example-org/example-app", "--environment", "production",
        "--environment-id", "100", "--reviewer", "User:101", "--branch", "main",
        "--branch-policies", str(example / "branches.json"), "--require-no-admin-bypass",
        "--jenkinsfile", str(source), "--input-line", "5", "--emit-disabled-preview",
        "--source-sha256",
    ]
    assert main([*args, "0" * 64]) == 1
    assert not capsys.readouterr().out

    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert main([*args, digest]) == 0
    output = capsys.readouterr().out
    mapping = json.loads(output.splitlines()[0].removeprefix("# Reviewed approval mapping: "))
    assert mapping["source"]["source_sha256"] == digest
    assert mapping["environment_id"] == 100
    assert "PB-INPUT" in output
    jobs = yaml.safe_load(output)["jobs"]
    assert jobs and all(job["if"] is False for job in jobs.values())
    assert all("environment" not in job for job in jobs.values())


def test_runnable_approval_preview_is_scoped_to_sandbox():
    import yaml

    from pipebridge.approvalpreview import render_sandbox_preview
    from pipebridge.errors import PipebridgeError

    mapping = {
        "repository": "marcelodevops/pipebridge-approval-sandbox",
        "environment": "approval-probe",
        "environment_id": 30791246041,
        "reviewers": ["User:33641613", "User:36630326"],
        "branch": "main",
    }
    with pytest.raises(PipebridgeError, match="dedicated sandbox"):
        render_sandbox_preview({**mapping, "repository": "example/production"})
    jobs = yaml.safe_load(render_sandbox_preview(mapping))["jobs"]
    assert mapping["repository"] in jobs["prepare"]["if"]
    assert jobs["gated"]["environment"] == mapping["environment"]
    assert jobs["gated"]["needs"] == "prepare"
    assert jobs["downstream"]["needs"] == "gated"
    assert [step["name"] for step in jobs["gated"]["steps"]] == [
        "Recheck environment settings after approval",
        "Verify approval for this run",
        "Restore inert file",
        "Verify contents and run gated body",
    ]


def test_approval_workflow_emits_only_reviewed_literal_steps():
    import yaml

    from pipebridge.analysis import analyze_source
    from pipebridge.approvalpreview import render_approval_workflow
    from pipebridge.errors import PipebridgeError

    source = """pipeline {
      agent any
      stages {
        stage('Deploy') {
          input { message 'Approve?' }
          steps { echo 'Reviewed marker' }
        }
      }
    }"""
    analysis = analyze_source(source)
    assert any(f.code == "PB-INPUT" and f.is_blocker for f in analysis.findings)
    span = analysis.input_approvals[0].span
    mapping = {
        "repository": "example/service",
        "environment": "release-gate",
        "environment_id": 12345,
        "reviewers": ["User:101", "User:202"],
        "branch": "main",
    }
    workflow = yaml.safe_load(render_approval_workflow(mapping, source, span))
    assert workflow["permissions"] == {"actions": "read"}
    assert "example/service" in workflow["jobs"]["prepare"]["if"]
    gated = workflow["jobs"]["gated"]
    assert gated["needs"] == "prepare"
    assert gated["environment"] == "release-gate"
    assert [step["name"] for step in gated["steps"]] == [
        "Recheck environment settings after approval",
        "Verify approval for this run",
        "Run migrated echo",
    ]
    assert "$GITHUB_RUN_ATTEMPT" in gated["steps"][1]["run"]
    assert "[101, 202]" in gated["steps"][1]["run"]
    assert "Reviewed marker" in gated["steps"][2]["run"]
    with pytest.raises(PipebridgeError, match="literal echo"):
        render_approval_workflow(mapping, source.replace("echo", "sh"), span)
