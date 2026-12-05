"""End-to-end CLI tests for `pipebridge discover-credentials`."""

from __future__ import annotations

from contextlib import contextmanager
import http.server
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import threading
import time

import pytest

from pipebridge.cli import main
from pipebridge.credentials import load_credential_map

_EXAMPLE_DIR = (
    Path(__file__).resolve().parent.parent / "examples" / "credential-discovery"
)


@contextmanager
def _mock_server(routes: dict[str, tuple[int, bytes]], *, ssl_context: ssl.SSLContext | None = None):
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            hits.append(path)
            status, body = routes.get(path, (404, b"{}"))
            if status == -1:
                time.sleep(1.5)
                status = 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if ssl_context is not None:
        server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], hits
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _j(obj: object) -> bytes:
    return json.dumps(obj).encode("utf-8")


def _generate_self_signed_cert(tmp_path: Path) -> tuple[Path, Path]:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl not available to generate local TLS test certificate")
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return cert_path, key_path


def test_cli_complete_discovery_tls_and_json_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cert_path, key_path = _generate_self_signed_cert(tmp_path)
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """
pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
                    sh 'echo "$DEPLOY_TOKEN"'
                }
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    auth_file = tmp_path / "jenkins-auth.json"
    auth_file.write_text(
        '{"username": "alice", "api_token": "cli-secret-token-never-leaked"}',
        encoding="utf-8",
    )
    if os.name == "posix":
        auth_file.chmod(0o600)

    routes = {
        "/job/team-a/credentials/api/json": (200, _j({"stores": []})),
        "/credentials/api/json": (200, _j({"stores": [{"urlName": "system"}]})),
        "/credentials/store/system/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/system/domain/_/api/json": (
            200,
            _j({"credentials": [{"id": "deploy-token", "typeName": "Secret text"}]}),
        ),
    }
    out_dir = tmp_path / "discovery-out"
    with _mock_server(routes, ssl_context=srv_ctx) as (port, _hits):
        rc = main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                f"https://127.0.0.1:{port}",
                "--jenkins-job",
                "team-a",
                "--jenkins-auth-file",
                str(auth_file),
                "--ca-bundle",
                str(cert_path),
                "--output",
                str(out_dir),
                "--format",
                "json",
            ]
        )

    captured = capsys.readouterr()
    assert rc == 0
    # stdout must contain one valid JSON document; diagnostics go to stderr.
    doc = json.loads(captured.out)
    assert doc["exit_code"] == 0
    assert doc["conversion_enabled"] is False
    assert doc["secrets_ready_implied"] is False
    assert "Wrote " in captured.err
    assert "cli-secret-token-never-leaked" not in captured.out
    assert "cli-secret-token-never-leaked" not in captured.err

    for name in (
        "credential-discovery.json",
        "credential-discovery.md",
        "proposed-credential-map.json",
    ):
        text = (out_dir / name).read_text(encoding="utf-8")
        assert "cli-secret-token-never-leaked" not in text

    loaded_map = load_credential_map(out_dir / "proposed-credential-map.json")
    assert loaded_map.entries["deploy-token"].secret == "DEPLOY_TOKEN"

    # Proposed map feeds offline convert; without --secrets-ready conversion stays blocked.
    mig_dir = tmp_path / "migration"
    rc_conv = main(
        [
            "convert",
            str(jf),
            "--credential-map",
            str(out_dir / "proposed-credential-map.json"),
            "--output",
            str(mig_dir),
        ]
    )
    assert rc_conv == 2


def test_cli_partial_discovery_with_example_fixtures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_USER", "env-user")
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_API_TOKEN", "env-token-redacted")

    routes = {
        "/job/team-a/job/restricted-sub/job/deploy-app/credentials/api/json": (
            200,
            _j({"stores": []}),
        ),
        "/job/team-a/job/restricted-sub/credentials/api/json": (403, b"{}"),
        "/job/team-a/credentials/api/json": (200, _j({"stores": [{"urlName": "folder"}]})),
        "/job/team-a/credentials/store/folder/api/json": (
            200,
            _j({"domains": [{"urlName": "_"}]}),
        ),
        "/job/team-a/credentials/store/folder/domain/_/api/json": (
            200,
            (_EXAMPLE_DIR / "fixtures/folder-team-a-domain-default.json").read_bytes(),
        ),
        "/credentials/api/json": (
            200,
            _j({"stores": [{"urlName": "system"}, {"urlName": "vault"}]}),
        ),
        "/credentials/store/system/api/json": (
            200,
            (_EXAMPLE_DIR / "fixtures/root-system-domains.json").read_bytes(),
        ),
        "/credentials/store/system/domain/_/api/json": (
            200,
            (_EXAMPLE_DIR / "fixtures/root-system-domain-default.json").read_bytes(),
        ),
        "/credentials/store/system/domain/prod-deploy/api/json": (
            200,
            _j({"credentials": []}),
        ),
        "/credentials/store/vault/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/vault/domain/_/api/json": (
            200,
            (_EXAMPLE_DIR / "fixtures/external-provider-store.json").read_bytes(),
        ),
    }

    out_dir = tmp_path / "out"
    with _mock_server(routes) as (port, _hits):
        rc = main(
            [
                "discover-credentials",
                str(_EXAMPLE_DIR / "sample.Jenkinsfile"),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--jenkins-job",
                "team-a/restricted-sub/deploy-app",
                "--allow-insecure-http",
                "--credential-map",
                str(_EXAMPLE_DIR / "existing-credential-map.json"),
                "--output",
                str(out_dir),
            ]
        )

    captured = capsys.readouterr()
    assert rc == 2
    assert "exit code 2" in captured.out
    assert "env-token-redacted" not in captured.out + captured.err
    assert json.loads((out_dir / "proposed-credential-map.json").read_text(encoding="utf-8")) == json.loads(
        (_EXAMPLE_DIR / "expected/proposed-credential-map.json").read_text(encoding="utf-8")
    )


def test_cli_auth_malformed_timeout_and_no_artifacts_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline { agent any stages { stage('S') { steps { echo 'ok' } } } }\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    # CLI token flag is rejected by parser (exit 1), no network or artifacts.
    assert main(["discover-credentials", str(jf), "--jenkins-url", "https://j.example", "--token", "bad"]) == 1
    capsys.readouterr()

    # Missing auth -> exit 1, no artifacts.
    monkeypatch.delenv("PIPEBRIDGE_JENKINS_USER", raising=False)
    monkeypatch.delenv("PIPEBRIDGE_JENKINS_API_TOKEN", raising=False)
    monkeypatch.delenv("JENKINS_USER", raising=False)
    monkeypatch.delenv("JENKINS_API_TOKEN", raising=False)
    assert (
        main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                "https://j.example",
                "--output",
                str(out_dir),
            ]
        )
        == 1
    )
    assert not out_dir.exists()
    capsys.readouterr()

    # Root 401, malformed JSON, and timeout -> exit 1, no artifacts, token redacted.
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_USER", "u")
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_API_TOKEN", "do-not-leak-tok")
    for routes in (
        {"/credentials/api/json": (401, b"{}")},
        {"/credentials/api/json": (200, b"<html>502</html>")},
        {"/credentials/api/json": (-1, b"{}")},
    ):
        with _mock_server(routes) as (port, _hits):
            rc = main(
                [
                    "discover-credentials",
                    str(jf),
                    "--jenkins-url",
                    f"http://127.0.0.1:{port}",
                    "--allow-insecure-http",
                    "--timeout",
                    "1",
                    "--output",
                    str(out_dir),
                ]
            )
        err = capsys.readouterr().err
        assert rc == 1
        assert "do-not-leak-tok" not in err
        assert not out_dir.exists()


def test_cli_overwrite_force_input_protection_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_USER", "u")
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_API_TOKEN", "t")

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline { agent any stages { stage('S') { steps { echo 'ok' } } } }\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    existing_md = out_dir / "credential-discovery.md"
    existing_md.write_text("original-md", encoding="utf-8")

    # Overwrite refusal must happen BEFORE contacting Jenkins (0 server hits).
    routes = {"/credentials/api/json": (200, _j({"stores": []}))}
    with _mock_server(routes) as (port, hits):
        rc = main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
                "--output",
                str(out_dir),
            ]
        )
    assert rc == 1
    assert hits == []
    assert existing_md.read_text(encoding="utf-8") == "original-md"
    capsys.readouterr()

    # Symlinked protected input collision must be rejected BEFORE contacting Jenkins.
    cmap = tmp_path / "real-map.json"
    cmap.write_text('{"schema_version": 1, "credentials": {}}', encoding="utf-8")
    alias = out_dir / "proposed-credential-map.json"
    alias.symlink_to(cmap)
    with _mock_server(routes) as (port, hits):
        rc_alias = main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
                "--credential-map",
                str(cmap),
                "--output",
                str(out_dir),
                "--force",
            ]
        )
    assert rc_alias == 1
    assert "protected input" in capsys.readouterr().err
    assert hits == []
    alias.unlink()

    # Simulated write failure during commit rolls back existing files byte-for-byte.
    real_replace = os.replace
    calls = {"n": 0}

    def failing_replace(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", failing_replace)
    with _mock_server(routes) as (port, _hits):
        rc_rb = main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
                "--output",
                str(out_dir),
                "--force",
            ]
        )
    assert rc_rb == 1
    assert "rolled back completely" in capsys.readouterr().err
    assert existing_md.read_text(encoding="utf-8") == "original-md"
    assert not (out_dir / "credential-discovery.json").exists()

    # With --force and normal os.replace, files are replaced cleanly.
    monkeypatch.setattr(os, "replace", real_replace)
    with _mock_server(routes) as (port, _hits):
        rc_ok = main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
                "--output",
                str(out_dir),
                "--force",
            ]
        )
    assert rc_ok == 0
    assert (out_dir / "credential-discovery.json").is_file()


def test_existing_analyze_and_convert_remain_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_USER", "u")
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_API_TOKEN", "t")

    def boom(*_args, **_kwargs):
        raise AssertionError("offline analyze/convert must never make network calls")

    monkeypatch.setattr("urllib.request.build_opener", boom)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline { agent any stages { stage('S') { steps { echo 'ok' } } } }\n",
        encoding="utf-8",
    )
    assert main(["analyze", str(jf)]) == 0
    assert main(["convert", str(jf), "--output", str(tmp_path / "mig")]) == 0
    capsys.readouterr()


def test_cli_incomplete_source_inventory_and_unrelated_blockers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_USER", "u")
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_API_TOKEN", "t")

    routes = {
        "/credentials/api/json": (200, _j({"stores": [{"urlName": "system"}]})),
        "/credentials/store/system/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/system/domain/_/api/json": (
            200,
            _j({"credentials": [{"id": "deploy-token", "typeName": "Secret text"}]}),
        ),
    }

    # Scripted / opaque source region with 0 extracted bindings must NOT exit 0.
    scripted_jf = tmp_path / "Scripted.Jenkinsfile"
    scripted_jf.write_text("node { sh 'echo hi' }\n", encoding="utf-8")
    with _mock_server(routes) as (port, _hits):
        rc_scripted = main(
            [
                "discover-credentials",
                str(scripted_jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
                "--format",
                "json",
            ]
        )
    doc_scripted = json.loads(capsys.readouterr().out)
    assert rc_scripted == 2
    assert doc_scripted["source_inventory_coverage"] == "incomplete"
    assert doc_scripted["lookup_coverage"] == "complete"
    assert any(g["code"] == "PB-SCRIPT" for g in doc_scripted["source_inventory_gaps"])

    # Unrelated migration blocker (PB-TRIGGER) does not mark source inventory incomplete.
    unrelated_jf = tmp_path / "Trigger.Jenkinsfile"
    unrelated_jf.write_text(
        """
pipeline {
    agent any
    triggers { cron('0 * * * *') }
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
                    sh 'echo "$DEPLOY_TOKEN"'
                }
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    with _mock_server(routes) as (port, _hits):
        rc_unrel = main(
            [
                "discover-credentials",
                str(unrelated_jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
                "--format",
                "json",
            ]
        )
    doc_unrel = json.loads(capsys.readouterr().out)
    assert rc_unrel == 0
    assert doc_unrel["source_inventory_coverage"] == "complete"
    assert doc_unrel["source_inventory_gaps"] == []


def test_cli_default_text_mode_without_output_renders_actionable_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_USER", "u")
    monkeypatch.setenv("PIPEBRIDGE_JENKINS_API_TOKEN", "t")

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """
pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
                    sh 'echo "$DEPLOY_TOKEN"'
                }
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    routes = {
        "/credentials/api/json": (200, _j({"stores": [{"urlName": "system"}]})),
        "/credentials/store/system/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/system/domain/_/api/json": (
            200,
            _j({"credentials": [{"id": "deploy-token", "typeName": "Secret text"}]}),
        ),
    }
    with _mock_server(routes) as (port, _hits):
        rc = main(
            [
                "discover-credentials",
                str(jf),
                "--jenkins-url",
                f"http://127.0.0.1:{port}",
                "--allow-insecure-http",
            ]
        )
    out = capsys.readouterr().out
    assert rc == 0
    assert "# Jenkins Credential Discovery Report" in out
    assert "`deploy-token`" in out
    assert "`DEPLOY_TOKEN`" in out
    assert "gh secret set DEPLOY_TOKEN" in out
