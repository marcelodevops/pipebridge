"""Focused unit tests for the read-only Jenkins Credentials API client."""

from __future__ import annotations

import base64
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

from pipebridge.jenkinsclient import (
    JenkinsAuth,
    JenkinsAuthError,
    JenkinsClient,
    JenkinsConfigError,
    JenkinsMalformedResponseError,
    JenkinsRedirectError,
    JenkinsTransportError,
    load_jenkins_auth,
    normalize_jenkins_url,
)

_FIXTURES_DIR = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "credential-discovery"
    / "fixtures"
)


@contextmanager
def _mock_server(handler_cls, *, ssl_context: ssl.SSLContext | None = None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    if ssl_context is not None:
        server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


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


def test_auth_redaction_and_env_loading(tmp_path: Path) -> None:
    auth = load_jenkins_auth(
        environ={
            "PIPEBRIDGE_JENKINS_USER": "alice",
            "PIPEBRIDGE_JENKINS_API_TOKEN": "super-secret-token-123",
        }
    )
    assert auth.username == "alice"
    assert "super-secret-token-123" not in repr(auth)
    assert "super-secret-token-123" not in str(auth)

    fallback = load_jenkins_auth(
        environ={"JENKINS_USER": "bob", "JENKINS_API_TOKEN": "fallback-tok"}
    )
    assert fallback.username == "bob"

    with pytest.raises(JenkinsConfigError):
        load_jenkins_auth(environ={})


def test_auth_file_permissions_and_formats(tmp_path: Path) -> None:
    auth_json = tmp_path / "auth.json"
    auth_json.write_text('{"username": "svc", "api_token": "tok-json"}', encoding="utf-8")
    if os.name == "posix":
        auth_json.chmod(0o644)
        with pytest.raises(JenkinsConfigError, match="permissive"):
            load_jenkins_auth(auth_file=auth_json)
        auth_json.chmod(0o600)
    loaded = load_jenkins_auth(auth_file=auth_json)
    assert loaded == JenkinsAuth(username="svc", api_token="tok-json")

    auth_kv = tmp_path / "auth.env"
    auth_kv.write_text("username=kvuser\napi_token=tok-kv\n", encoding="utf-8")
    if os.name == "posix":
        auth_kv.chmod(0o600)
    assert load_jenkins_auth(auth_file=auth_kv) == JenkinsAuth("kvuser", "tok-kv")


def test_url_normalization_rejects_embedded_creds_and_insecure_http() -> None:
    with pytest.raises(JenkinsConfigError, match="insecure http://"):
        normalize_jenkins_url("http://jenkins.example.com")
    with pytest.raises(JenkinsConfigError, match="embedded credentials"):
        normalize_jenkins_url("https://user:secret@jenkins.example.com")
    base, origin = normalize_jenkins_url("https://jenkins.example.com:8443/jenkins/")
    assert base == "https://jenkins.example.com:8443/jenkins"
    assert origin == ("https", "jenkins.example.com", 8443)


def test_context_prefix_get_only_and_allowlist_filtering() -> None:
    recorded_requests: list[tuple[str, str, str | None]] = []
    domains_json = (_FIXTURES_DIR / "root-system-domains.json").read_text(encoding="utf-8")
    unexpected_json = (_FIXTURES_DIR / "redacted-and-unexpected-fields.json").read_text(
        encoding="utf-8"
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            recorded_requests.append(("GET", self.path, self.headers.get("Authorization")))
            if self.path.startswith("/jenkins/credentials/api/json"):
                body = json.dumps(
                    {"stores": {"system": {"displayName": "System", "urlName": "system"}}}
                ).encode("utf-8")
            elif self.path.startswith("/jenkins/credentials/store/system/api/json"):
                body = domains_json.encode("utf-8")
            elif self.path.startswith(
                "/jenkins/job/team-a/job/my%20app/credentials/store/folder/domain/_/api/json"
            ):
                body = unexpected_json.encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    auth = JenkinsAuth("alice", "secret-token-xyz")
    expected_auth = "Basic " + base64.b64encode(b"alice:secret-token-xyz").decode("ascii")
    with _mock_server(Handler) as (_srv, port):
        client = JenkinsClient(
            f"http://127.0.0.1:{port}/jenkins/",
            auth,
            allow_insecure_http=True,
        )
        client.probe_root_auth()
        stores = client.list_stores()
        domains = client.list_domains("system")
        creds = client.list_domain_credentials("folder", "_", job_path="team-a/my app")

    assert all(method == "GET" for method, _, _ in recorded_requests)
    assert all(hdr == expected_auth for _, _, hdr in recorded_requests)
    assert stores.status == "ok" and stores.stores[0].store_id == "system"
    assert domains.status == "ok" and [d.url_name for d in domains.domains] == [
        "_",
        "prod-deploy",
    ]
    assert creds.status == "ok" and len(creds.credentials) == 1
    c = creds.credentials[0]
    assert c.id == "deploy-token"
    assert c.type_name == "Secret text"
    assert c.description == "Sanitized test with | pipe and ANSI"
    assert not hasattr(c, "secret")
    assert not hasattr(c, "password")
    assert not hasattr(c, "apiToken")
    assert not hasattr(c, "privateKey")


def test_cross_origin_redirect_rejected_without_forwarding_auth() -> None:
    target_hits: list[str] = []

    class TargetHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            target_hits.append(self.headers.get("Authorization") or "")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format, *args):  # noqa: A002
            return

    with _mock_server(TargetHandler) as (_target_srv, target_port):

        class RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target_port}/steal")
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002
                return

        auth = JenkinsAuth("alice", "do-not-forward-token")
        with _mock_server(RedirectHandler) as (_src_srv, src_port):
            client = JenkinsClient(
                f"http://127.0.0.1:{src_port}",
                auth,
                allow_insecure_http=True,
            )
            with pytest.raises(JenkinsRedirectError, match="cross-origin") as exc_info:
                client.list_stores()
            assert "do-not-forward-token" not in str(exc_info.value)
    assert target_hits == []


def test_same_origin_redirect_succeeds() -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/credentials/api/json"):
                self.send_response(302)
                self.send_header("Location", "/alt/credentials/api/json")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"stores": {"system": {"urlName": "system"}}}')

        def log_message(self, format, *args):  # noqa: A002
            return

    with _mock_server(Handler) as (_srv, port):
        client = JenkinsClient(
            f"http://127.0.0.1:{port}",
            JenkinsAuth("alice", "tok"),
            allow_insecure_http=True,
        )
        res = client.list_stores()
    assert res.status == "ok" and res.stores[0].store_id == "system"


def test_tls_verification_and_custom_ca_bundle(tmp_path: Path) -> None:
    cert_path, key_path = _generate_self_signed_cert(tmp_path)
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"stores": {}}')

        def log_message(self, format, *args):  # noqa: A002
            return

    with _mock_server(Handler, ssl_context=srv_ctx) as (_srv, port):
        auth = JenkinsAuth("alice", "tok")
        default_client = JenkinsClient(f"https://127.0.0.1:{port}", auth)
        with pytest.raises(JenkinsTransportError, match="TLS"):
            default_client.probe_root_auth()

        ca_client = JenkinsClient(
            f"https://127.0.0.1:{port}", auth, ca_bundle=cert_path
        )
        ca_client.probe_root_auth()


def test_timeout_oversized_and_malformed_responses() -> None:
    malformed_bytes = (_FIXTURES_DIR / "malformed-response.txt").read_bytes()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if "slow" in self.path:
                time.sleep(1.5)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if "oversized" in self.path:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"stores": {}}' + b" " * 512)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(malformed_bytes)

        def log_message(self, format, *args):  # noqa: A002
            return

    auth = JenkinsAuth("alice", "tok-never-leaked")
    with _mock_server(Handler) as (_srv, port):
        slow_client = JenkinsClient(
            f"http://127.0.0.1:{port}", auth, timeout=1.0, allow_insecure_http=True
        )
        with pytest.raises(JenkinsTransportError):
            slow_client.list_stores(job_path="slow")

        small_client = JenkinsClient(
            f"http://127.0.0.1:{port}",
            auth,
            allow_insecure_http=True,
            max_response_bytes=64,
        )
        with pytest.raises(JenkinsMalformedResponseError, match="maximum size"):
            small_client.list_stores(job_path="oversized")

        bad_client = JenkinsClient(
            f"http://127.0.0.1:{port}", auth, allow_insecure_http=True
        )
        with pytest.raises(JenkinsMalformedResponseError, match="not valid JSON") as exc:
            bad_client.list_stores(job_path="malformed")
        assert "502 Bad Gateway" not in str(exc.value)
        assert "tok-never-leaked" not in str(exc.value)


def test_root_vs_subresource_401_403_404_and_500() -> None:
    mode = {"root": 403}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if "/job/unauth/" in self.path:
                self.send_response(401)
            elif "/job/forbidden/" in self.path:
                self.send_response(403)
            elif "/job/missing/" in self.path:
                self.send_response(404)
            elif self.path.startswith("/credentials/"):
                self.send_response(mode["root"])
            else:
                self.send_response(500)
            self.end_headers()
            self.wfile.write(b"raw-error-body-must-not-leak")

        def log_message(self, format, *args):  # noqa: A002
            return

    auth = JenkinsAuth("alice", "secret-tok")
    with _mock_server(Handler) as (_srv, port):
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", auth, allow_insecure_http=True
        )
        mode["root"] = 403
        with pytest.raises(JenkinsAuthError, match="HTTP 403"):
            client.probe_root_auth()

        mode["root"] = 401
        with pytest.raises(JenkinsAuthError, match="HTTP 401"):
            client.probe_root_auth()
        with pytest.raises(JenkinsAuthError, match="HTTP 401"):
            client.list_stores()

        mode["root"] = 404
        with pytest.raises(JenkinsTransportError, match="HTTP 404"):
            client.probe_root_auth()

        assert client.list_stores(job_path="unauth").status == "unauthorized"
        assert client.list_domains("folder", job_path="unauth").status == "unauthorized"
        assert (
            client.list_domain_credentials("folder", "_", job_path="unauth").status
            == "unauthorized"
        )
        assert client.list_stores(job_path="forbidden").status == "forbidden"
        assert client.list_domains("folder", job_path="forbidden").status == "forbidden"
        assert (
            client.list_domain_credentials("folder", "_", job_path="forbidden").status
            == "forbidden"
        )
        assert client.list_stores(job_path="missing").status == "not_found"
        with pytest.raises(JenkinsTransportError, match="HTTP 500") as exc:
            client.list_stores(job_path="server-err")
        assert "raw-error-body-must-not-leak" not in str(exc.value)
        assert "secret-tok" not in str(exc.value)


def test_missing_or_null_collections_rejected_while_verified_empty_succeeds() -> None:
    payloads = {
        "/job/empty-obj/credentials/api/json": b"{}",
        "/job/null-stores/credentials/api/json": b'{"stores": null}',
        "/job/null-domains/credentials/store/folder/api/json": b'{"domains": null}',
        "/job/null-creds/credentials/store/folder/domain/_/api/json": b'{"credentials": null}',
        "/job/verified-empty/credentials/api/json": b'{"stores": []}',
        "/job/verified-empty/credentials/store/folder/api/json": b'{"domains": []}',
        "/job/verified-empty/credentials/store/folder/domain/_/api/json": b'{"credentials": []}',
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = payloads.get(path, b"{}")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    with _mock_server(Handler) as (_srv, port):
        client = JenkinsClient(
            f"http://127.0.0.1:{port}",
            JenkinsAuth("alice", "tok"),
            allow_insecure_http=True,
        )
        with pytest.raises(JenkinsMalformedResponseError, match="stores"):
            client.probe_root_auth()
        with pytest.raises(JenkinsMalformedResponseError, match="stores"):
            client.list_stores(job_path="empty-obj")
        with pytest.raises(JenkinsMalformedResponseError, match="stores"):
            client.list_stores(job_path="null-stores")
        with pytest.raises(JenkinsMalformedResponseError, match="domains"):
            client.list_domains("folder", job_path="null-domains")
        with pytest.raises(JenkinsMalformedResponseError, match="credentials"):
            client.list_domain_credentials("folder", "_", job_path="null-creds")

        s_res = client.list_stores(job_path="verified-empty")
        d_res = client.list_domains("folder", job_path="verified-empty")
        c_res = client.list_domain_credentials("folder", "_", job_path="verified-empty")
        assert s_res.status == "ok" and s_res.stores == ()
        assert d_res.status == "ok" and d_res.domains == ()
        assert c_res.status == "ok" and c_res.credentials == ()
