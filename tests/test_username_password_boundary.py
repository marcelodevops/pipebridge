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


def test_proposed_schema_two_rejected_without_replacing_artifacts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Jenkinsfile").write_text(source(PAIR))
    (tmp_path / "map.json").write_text(json.dumps({"schema_version": 2, "credentials": {
        "registry-login": {"type": "usernamePassword",
                           "username_secret": "REGISTRY_USERNAME",
                           "password_secret": "REGISTRY_PASSWORD"}}}))
    output = tmp_path / "migration"
    output.mkdir()
    prior = output / "workflow.yml"
    prior.write_bytes(b"previous-reviewed-artifact\n")
    assert main(["convert", "Jenkinsfile", "--credential-map", "map.json",
                 "--secrets-ready", "--output", "migration"]) == 1
    assert prior.read_bytes() == b"previous-reviewed-artifact\n"
    assert set(output.iterdir()) == {prior}
