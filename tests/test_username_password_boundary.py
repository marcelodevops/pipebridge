"""Lock the existing fail-closed boundary before introducing typed maps."""
import json

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.credentials import load_credential_map
from pipebridge.model import STATUS_UNSUPPORTED
from pipebridge.workflow import generate_workflow


def source(header):
    return f"""pipeline {{
    agent any
    stages {{
        stage('Publish') {{
            steps {{
                sh 'echo before'
                withCredentials([{header}]) {{
                    sh 'echo consumer-marker'
                }}
                sh 'echo after'
            }}
        }}
    }}
}}
"""


PAIR = "usernamePassword(credentialsId: 'registry-login', usernameVariable: 'LOGIN_USER', passwordVariable: 'LOGIN_PASSWORD')"


@pytest.mark.parametrize("acknowledge", [False, True])
def test_v1_mapping_never_enables_username_password(tmp_path, acknowledge):
    mapping = tmp_path / "map.json"
    mapping.write_text(json.dumps({"schema_version": 1, "credentials": {
        "registry-login": {"secret": "LEGACY_SECRET"}}}))
    result = analyze_source(source(PAIR), load_credential_map(mapping),
                            secrets_ready=acknowledge)
    assert result.conversion_blocked
    assert any(f.code == "PB-CRED" for f in result.findings)
    entry, = result.credential_inventory.entries
    assert entry.status == STATUS_UNSUPPORTED
    assert entry.credential_id == "registry-login"
    assert entry.variables == ("LOGIN_USER", "LOGIN_PASSWORD")
    assert entry.secret_name is None
    workflow = generate_workflow(result)
    assert all(job["if"] is False for job in yaml.safe_load(workflow)["jobs"].values())
    assert "secrets.LEGACY_SECRET" not in workflow
    assert "consumer-marker" not in workflow


@pytest.mark.parametrize("header", [
    PAIR.replace("'LOGIN_PASSWORD'", "env.DYNAMIC"),
    PAIR.replace("passwordVariable: 'LOGIN_PASSWORD'", "extra: 'LOGIN_PASSWORD'"),
    PAIR.replace("passwordVariable: 'LOGIN_PASSWORD'", "usernameVariable: 'LOGIN_PASSWORD'"),
    PAIR + ", string(credentialsId: 'token', variable: 'TOKEN')",
])
def test_invalid_pair_header_has_no_guessed_roles(header):
    result = analyze_source(source(header))
    assert result.conversion_blocked
    entry, = result.credential_inventory.entries
    assert entry.status == STATUS_UNSUPPORTED
    assert entry.credential_id is None
    assert entry.variables == ()
    assert "consumer-marker" not in generate_workflow(result)


def test_invalid_schema_two_rejected_without_replacing_artifacts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Jenkinsfile").write_text(source(PAIR))
    (tmp_path / "map.json").write_text(json.dumps({"schema_version": 2, "credentials": {
        "registry-login": {"type": "usernamePassword",
                           "username_secret": "REGISTRY_USERNAME",
                           "password_secret": "REGISTRY_USERNAME"}}}))
    output = tmp_path / "migration"
    output.mkdir()
    prior = output / "workflow.yml"
    prior.write_bytes(b"previous-reviewed-artifact\n")
    assert main(["convert", "Jenkinsfile", "--credential-map", "map.json",
                 "--secrets-ready", "--output", "migration"]) == 1
    assert prior.read_bytes() == b"previous-reviewed-artifact\n"
    assert set(output.iterdir()) == {prior}


def typed_map(tmp_path, entries):
    path = tmp_path / "typed.json"
    path.write_text(json.dumps({"schema_version": 2, "credentials": entries}))
    return load_credential_map(path)


PAIR_MAP = {"type": "usernamePassword", "username_secret": "REGISTRY_USERNAME",
            "password_secret": "REGISTRY_PASSWORD"}


@pytest.mark.parametrize("acknowledge", [False, True])
def test_typed_pair_static_roles_never_enable(tmp_path, acknowledge):
    from pipebridge.reporting import build_report, render_markdown_report
    mapping = typed_map(tmp_path, {"registry-login": PAIR_MAP})
    result = analyze_source(source(PAIR), mapping, secrets_ready=acknowledge)
    assert result.conversion_blocked
    entry, = result.credential_inventory.entries
    assert entry.status == STATUS_UNSUPPORTED
    assert entry.secret_name is None
    assert entry.mapped_roles == (("username", "LOGIN_USER", "REGISTRY_USERNAME"),
                                  ("password", "LOGIN_PASSWORD", "REGISTRY_PASSWORD"))
    report = build_report(result, "Jenkinsfile", None)
    assert report["credentials"]["required_secrets"] == []
    assert len(report["credentials"]["bindings"][0]["mapped_roles"]) == 2
    assert "Typed mapping review (not enabled)" in render_markdown_report(report)
    workflow = generate_workflow(result)
    assert all(job["if"] is False for job in yaml.safe_load(workflow)["jobs"].values())
    assert "REGISTRY_USERNAME" not in workflow and "REGISTRY_PASSWORD" not in workflow
    assert "consumer-marker" not in workflow


@pytest.mark.parametrize("spec", [
    {"type": "usernamePassword", "username_secret": "X"},
    {**PAIR_MAP, "password_secret": "REGISTRY_USERNAME"},
    {**PAIR_MAP, "password_secret": "github_token"},
    {**PAIR_MAP, "password_secret": "GITHUB_TOKEN"},
    {**PAIR_MAP, "password_secret": 42},
    {**PAIR_MAP, "password_secret": "unsafe secret value"},
    {**PAIR_MAP, "value": "synthetic"},
    {"type": "file", "secret": "X"},
    {"secret": "X"},
])
def test_strict_schema_two_rejects_invalid_entries(tmp_path, spec):
    from pipebridge.credentials import CredentialMapError
    with pytest.raises(CredentialMapError):
        typed_map(tmp_path, {"registry-login": spec})


def test_cross_role_collision_rejected(tmp_path):
    from pipebridge.credentials import CredentialMapError
    with pytest.raises(CredentialMapError):
        typed_map(tmp_path, {"registry-login": PAIR_MAP,
                             "token": {"type": "string", "secret": "REGISTRY_PASSWORD"}})


def test_typed_string_preserves_v1_behavior(tmp_path):
    mapping = typed_map(tmp_path, {"registry-login": {"type": "string", "secret": "LEGACY_SECRET"}})
    result = analyze_source(source("string(credentialsId: 'registry-login', variable: 'TOKEN')"),
                            mapping, secrets_ready=True)
    assert not result.conversion_blocked
    assert "${{ secrets.LEGACY_SECRET }}" in generate_workflow(result)


def test_typed_pair_cannot_satisfy_string_binding(tmp_path):
    mapping = typed_map(tmp_path, {"registry-login": PAIR_MAP})
    result = analyze_source(source("string(credentialsId: 'registry-login', variable: 'TOKEN')"),
                            mapping, secrets_ready=True)
    assert result.conversion_blocked
    assert any(f.code == "PB-CRED-MAP" for f in result.findings)
    assert "REGISTRY_USERNAME" not in generate_workflow(result)


def test_pair_variable_collision_not_mapped(tmp_path):
    mapping = typed_map(tmp_path, {"registry-login": PAIR_MAP})
    result = analyze_source(source(PAIR.replace("LOGIN_PASSWORD", "login_user")), mapping)
    assert result.conversion_blocked
    assert not result.credential_inventory.entries[0].mapped_roles
    assert any(f.code == "PB-CRED-MAP" for f in result.findings)


def test_discovery_preserves_typed_map(tmp_path):
    from pipebridge.credentialdiscovery import DiscoveryInventoryResult
    from pipebridge.credentialreport import build_credential_discovery_artifacts
    mapping = typed_map(tmp_path, {"registry-login": PAIR_MAP,
                                  "token": {"type": "string", "secret": "LEGACY_SECRET"}})
    discovery = DiscoveryInventoryResult(jenkins_url="https://jenkins.example.com",
        jenkins_job=None, folder_context_searched=False, lookup_coverage="complete",
        contexts_queried=(), records=(), has_provider_limitation=False)
    artifacts = build_credential_discovery_artifacts(discovery, mapping)
    assert artifacts.proposed_map == {"schema_version": 2, "credentials": {
        "registry-login": PAIR_MAP, "token": {"type": "string", "secret": "LEGACY_SECRET"}}}
    assert artifacts.report_json["required_secrets"] == ["LEGACY_SECRET"]
    assert "gh secret set REGISTRY_USERNAME" not in artifacts.report_markdown
    assert "gh secret set REGISTRY_PASSWORD" not in artifacts.report_markdown
    assert not artifacts.report_json["conversion_enabled"]


def test_duplicate_json_members_rejected(tmp_path):
    from pipebridge.credentials import CredentialMapError
    path = tmp_path / "dup.json"
    path.write_text('{"schema_version":2,"credentials":{"registry-login":{"type":"usernamePassword","username_secret":"A","password_secret":"B","password_secret":"C"}}}')
    with pytest.raises(CredentialMapError, match="duplicate JSON member"):
        load_credential_map(path)


def test_mixed_binding_types_never_resolve_string(tmp_path):
    mapping = typed_map(tmp_path, {"registry-login": {"type": "string", "secret": "LEGACY_SECRET"}})
    code = source(PAIR).replace("sh 'echo after'", """sh 'echo after'
        withCredentials([string(credentialsId: 'registry-login', variable: 'TOKEN')]) {
            sh 'echo string consumer'
        }""")
    result = analyze_source(code, mapping, secrets_ready=True)
    assert result.conversion_blocked
    assert all(e.status != "resolved" for e in result.credential_inventory.entries)
    assert "LEGACY_SECRET" not in generate_workflow(result)


def test_discovery_pair_roles_remain_unsupported(tmp_path):
    from pipebridge.credentialdiscovery import DiscoveryInventoryResult, DiscoveredCredentialRecord
    from pipebridge.credentialreport import build_credential_discovery_artifacts
    from pipebridge.model import Span
    mapping = typed_map(tmp_path, {"registry-login": PAIR_MAP})
    rec = DiscoveredCredentialRecord(binding_id="cred-1", binding_type="usernamePassword",
        credential_id="registry-login", variable=None, variables=("LOGIN_USER", "LOGIN_PASSWORD"),
        stage_name="Publish", span=Span(1, 1), source_path=None, call_chain=(),
        discovery_status="not_found", lookup_coverage="complete", candidates=())
    discovery = DiscoveryInventoryResult(jenkins_url="https://jenkins.example.com",
        jenkins_job=None, folder_context_searched=False, lookup_coverage="complete",
        contexts_queried=(), records=(rec,), has_provider_limitation=False)
    artifact = build_credential_discovery_artifacts(discovery, mapping)
    row, = artifact.report_json["credentials"]
    assert row["binding_translation_status"] == "unsupported"
    assert row["mapping_status"] == "unsupported_binding"
    assert [role["role"] for role in row["mapped_roles"]] == ["username", "password"]
    assert artifact.report_json["exit_code"] == 2
