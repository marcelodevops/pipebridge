"""Tests for Increment 2: unsupported-binding metadata and context resolver."""

from __future__ import annotations

from contextlib import contextmanager
import http.server
import json
from pathlib import Path
import threading

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.credentialdiscovery import (
    build_ancestor_chain,
    format_context_path,
    resolve_credential_contexts,
)
from pipebridge.credentials import load_credential_map
from pipebridge.findings import PB_CRED, PB_CRED_MAP_UNUSED
from pipebridge.jenkinsclient import (
    JenkinsAuth,
    JenkinsClient,
    JenkinsConfigError,
    JenkinsMalformedResponseError,
)
from pipebridge.model import STATUS_PENDING, STATUS_RESOLVED, STATUS_UNSUPPORTED


@contextmanager
def _mock_server(routes: dict[str, tuple[int, bytes]]):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            status, body = routes.get(path, (404, b"{}"))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _j(obj: object) -> bytes:
    return json.dumps(obj).encode("utf-8")


def test_unsupported_binding_metadata_extracted_and_blocked() -> None:
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([usernamePassword(credentialsId: 'docker-hub', usernameVariable: 'DOCKER_USER', passwordVariable: 'DOCKER_PASS')]) {
                    sh 'echo "$DOCKER_USER"'
                }
                withCredentials([file(credentialsId: 'kubeconfig-id', variable: 'KUBECONFIG')]) {
                    sh 'echo "$KUBECONFIG"'
                }
                withCredentials([sshUserPrivateKey(credentialsId: 'ssh-deploy', keyFileVariable: 'SSH_KEY', usernameVariable: 'SSH_USER')]) {
                    sh 'echo "$SSH_USER"'
                }
                withCredentials([string(credentialsId: 'good-str', variable: 'STR_VAR')]) {
                    sh 'echo "$STR_VAR"'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile)
    entries = analysis.credential_inventory.entries
    assert len(entries) == 4

    up, f_entry, ssh, s_entry = entries
    assert up.binding_type == "usernamePassword"
    assert up.credential_id == "docker-hub"
    assert up.variables == ("DOCKER_USER", "DOCKER_PASS")
    assert up.status == STATUS_UNSUPPORTED

    assert f_entry.binding_type == "file"
    assert f_entry.credential_id == "kubeconfig-id"
    assert f_entry.variables == ("KUBECONFIG",)
    assert f_entry.status == STATUS_UNSUPPORTED

    assert ssh.binding_type == "sshUserPrivateKey"
    assert ssh.credential_id == "ssh-deploy"
    assert ssh.variables == ("SSH_KEY", "SSH_USER")
    assert ssh.status == STATUS_UNSUPPORTED

    assert s_entry.binding_type == "string"
    assert s_entry.credential_id == "good-str"
    assert s_entry.variable == "STR_VAR"
    assert s_entry.variables == ("STR_VAR",)
    # Stage was cleared because unsupported bindings blocked it, yet inventory survived!
    assert analysis.pipeline.stages[0].blocked is True
    assert analysis.pipeline.stages[0].steps == []
    assert any(f.code == PB_CRED for f in analysis.findings)


def test_dynamic_malformed_and_multi_entry_bindings_have_no_guessed_metadata() -> None:
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Bad') {
            steps {
                withCredentials([usernamePassword(credentialsId: "${env.DYN}", usernameVariable: 'U', passwordVariable: 'P')]) {
                    sh 'echo 1'
                }
                withCredentials([file(credentialsId: 'only-id')]) {
                    sh 'echo 2'
                }
                withCredentials([string(credentialsId: 'a', variable: 'A'), file(credentialsId: 'b', variable: 'B')]) {
                    sh 'echo 3'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile)
    for entry in analysis.credential_inventory.entries:
        assert entry.status == STATUS_UNSUPPORTED
        assert entry.credential_id is None
        assert entry.variables == ()


def test_unused_credential_map_still_fires_for_unsupported_binding_id(tmp_path: Path) -> None:
    map_path = tmp_path / "map.json"
    map_path.write_text(
        '{"schema_version": 1, "credentials": {"docker-hub": {"secret": "DOCKER_HUB"}}}',
        encoding="utf-8",
    )
    cmap = load_credential_map(map_path)
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([usernamePassword(credentialsId: 'docker-hub', usernameVariable: 'U', passwordVariable: 'P')]) {
                    sh 'echo "$U"'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile, credential_map=cmap)
    assert any(f.code == PB_CRED_MAP_UNUSED for f in analysis.findings)


def test_resolver_complete_coverage_found_ambiguous_and_not_found() -> None:
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                withCredentials([string(credentialsId: 'root-cred', variable: 'R')]) {
                    sh 'echo "$R"'
                }
                withCredentials([string(credentialsId: 'folder-cred', variable: 'F')]) {
                    sh 'echo "$F"'
                }
                withCredentials([string(credentialsId: 'dup-ctx', variable: 'D1')]) {
                    sh 'echo "$D1"'
                }
                withCredentials([string(credentialsId: 'dup-domain', variable: 'D2')]) {
                    sh 'echo "$D2"'
                }
                withCredentials([string(credentialsId: 'absent-cred', variable: 'A')]) {
                    sh 'echo "$A"'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile)
    routes = {
        "/job/team-a/job/app/credentials/api/json": (200, _j({"stores": []})),
        "/job/team-a/credentials/api/json": (200, _j({"stores": [{"urlName": "folder"}]})),
        "/job/team-a/credentials/store/folder/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/job/team-a/credentials/store/folder/domain/_/api/json": (
            200,
            _j(
                {
                    "credentials": [
                        {"id": "folder-cred", "typeName": "Secret text"},
                        {"id": "dup-ctx", "typeName": "Secret text"},
                    ]
                }
            ),
        ),
        "/credentials/api/json": (200, _j({"stores": [{"urlName": "system"}]})),
        "/credentials/store/system/api/json": (
            200,
            _j({"domains": [{"urlName": "_"}, {"urlName": "prod"}]}),
        ),
        "/credentials/store/system/domain/_/api/json": (
            200,
            _j(
                {
                    "credentials": [
                        {"id": "root-cred", "typeName": "Secret text"},
                        {"id": "dup-ctx", "typeName": "Secret text"},
                        {"id": "dup-domain", "typeName": "Secret text"},
                    ]
                }
            ),
        ),
        "/credentials/store/system/domain/prod/api/json": (
            200,
            _j({"credentials": [{"id": "dup-domain", "typeName": "Secret text"}]}),
        ),
    }

    with _mock_server(routes) as port:
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", JenkinsAuth("u", "t"), allow_insecure_http=True
        )
        res = resolve_credential_contexts(
            analysis.credential_inventory, client, jenkins_job="team-a/app"
        )

    assert res.lookup_coverage == "complete"
    assert res.has_provider_limitation is False
    assert res.folder_context_searched is True
    by_id = {r.credential_id: r for r in res.records}

    assert by_id["root-cred"].discovery_status == "found"
    assert by_id["root-cred"].candidates[0].identity == ("/", "system", "_", "root-cred")

    assert by_id["folder-cred"].discovery_status == "found"
    assert by_id["folder-cred"].candidates[0].identity == (
        "/job/team-a",
        "folder",
        "_",
        "folder-cred",
    )

    assert by_id["dup-ctx"].discovery_status == "ambiguous"
    assert [c.context_path for c in by_id["dup-ctx"].candidates] == ["/job/team-a", "/"]

    assert by_id["dup-domain"].discovery_status == "ambiguous"
    assert [c.domain_name for c in by_id["dup-domain"].candidates] == ["_", "prod"]

    assert by_id["absent-cred"].discovery_status == "not_found"
    assert by_id["absent-cred"].candidates == ()


def test_empty_external_provider_store_prevents_not_found() -> None:
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                withCredentials([string(credentialsId: 'unlisted-cred', variable: 'U')]) {
                    sh 'echo "$U"'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile)
    routes = {
        "/credentials/api/json": (
            200,
            _j({"stores": [{"urlName": "system"}, {"urlName": "vault"}]}),
        ),
        "/credentials/store/system/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/system/domain/_/api/json": (200, _j({"credentials": []})),
        "/credentials/store/vault/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/vault/domain/_/api/json": (200, _j({"credentials": []})),
    }

    with _mock_server(routes) as port:
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", JenkinsAuth("u", "t"), allow_insecure_http=True
        )
        res = resolve_credential_contexts(analysis.credential_inventory, client)

    assert res.has_provider_limitation is True
    assert res.lookup_coverage == "incomplete"
    assert res.records[0].discovery_status == "provider_limited"


def test_builtin_match_alongside_external_provider_is_incomplete_coverage() -> None:
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                withCredentials([string(credentialsId: 'root-cred', variable: 'R')]) {
                    sh 'echo "$R"'
                }
                withCredentials([string(credentialsId: 'vault-cred', variable: 'V')]) {
                    sh 'echo "$V"'
                }
                withCredentials([string(credentialsId: 'absent-cred', variable: 'A')]) {
                    sh 'echo "$A"'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile)
    routes = {
        "/credentials/api/json": (
            200,
            _j({"stores": [{"urlName": "system"}, {"urlName": "vault"}]}),
        ),
        "/credentials/store/system/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/system/domain/_/api/json": (
            200,
            _j({"credentials": [{"id": "root-cred", "typeName": "Secret text"}]}),
        ),
        "/credentials/store/vault/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/vault/domain/_/api/json": (
            200,
            _j({"credentials": [{"id": "vault-cred", "typeName": "Vault Token"}]}),
        ),
    }

    with _mock_server(routes) as port:
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", JenkinsAuth("u", "t"), allow_insecure_http=True
        )
        res = resolve_credential_contexts(analysis.credential_inventory, client)

    assert res.has_provider_limitation is True
    assert res.lookup_coverage == "incomplete"
    by_id = {r.credential_id: r for r in res.records}
    assert by_id["root-cred"].discovery_status == "incomplete_coverage"
    assert by_id["root-cred"].candidates[0].identity == ("/", "system", "_", "root-cred")
    assert by_id["vault-cred"].discovery_status == "provider_limited"
    assert by_id["vault-cred"].candidates[0].is_external_provider is True
    assert by_id["absent-cred"].discovery_status == "provider_limited"


@pytest.mark.parametrize("sub_status", [401, 403, 404])
def test_incomplete_coverage_prevents_found_and_not_found(sub_status: int) -> None:
    jenkinsfile = """
pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                withCredentials([string(credentialsId: 'visible-id', variable: 'V')]) {
                    sh 'echo "$V"'
                }
                withCredentials([string(credentialsId: 'missing-id', variable: 'M')]) {
                    sh 'echo "$M"'
                }
            }
        }
    }
}
"""
    analysis = analyze_source(jenkinsfile)
    routes = {
        "/job/team-a/job/hidden/credentials/api/json": (sub_status, b"{}"),
        "/job/team-a/credentials/api/json": (200, _j({"stores": []})),
        "/credentials/api/json": (200, _j({"stores": [{"urlName": "system"}]})),
        "/credentials/store/system/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/system/domain/_/api/json": (
            200,
            _j({"credentials": [{"id": "visible-id", "typeName": "Secret text"}]}),
        ),
    }

    with _mock_server(routes) as port:
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", JenkinsAuth("u", "t"), allow_insecure_http=True
        )
        res = resolve_credential_contexts(
            analysis.credential_inventory, client, jenkins_job="team-a/hidden"
        )

    assert res.lookup_coverage == "incomplete"
    by_id = {r.credential_id: r for r in res.records}
    # Visible match + inaccessible/unverified context NEVER establishes uniqueness.
    assert by_id["visible-id"].discovery_status == "incomplete_coverage"
    assert len(by_id["visible-id"].candidates) == 1
    # Missing + incomplete coverage NEVER emits not_found.
    assert by_id["missing-id"].discovery_status == "inaccessible"


def test_resolver_traversal_bounds_and_malformed_response() -> None:
    deep_job = "/".join(f"f{i}" for i in range(17))
    with pytest.raises(JenkinsConfigError, match="maximum depth"):
        build_ancestor_chain(deep_job)
    with pytest.raises(JenkinsConfigError, match="maximum depth"):
        format_context_path(deep_job)

    analysis = analyze_source(
        "pipeline { agent any stages { stage('S') { steps { echo 'ok' } } } }"
    )
    too_many_stores = [{"urlName": f"s{i}"} for i in range(17)]
    routes = {
        "/credentials/api/json": (200, _j({"stores": too_many_stores})),
    }
    with _mock_server(routes) as port:
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", JenkinsAuth("u", "t"), allow_insecure_http=True
        )
        with pytest.raises(JenkinsMalformedResponseError, match="exceeds bound"):
            resolve_credential_contexts(analysis.credential_inventory, client)
