"""Tests for Increment 3: proposed credential-map generation and guidance reports."""

from __future__ import annotations

from contextlib import contextmanager
import http.server
import json
from pathlib import Path
import threading

from pipebridge.analysis import analyze_source
from pipebridge.credentialdiscovery import (
    ContextQualifiedCredential,
    ContextQueryOutcome,
    DiscoveredCredentialRecord,
    DiscoveryInventoryResult,
    resolve_credential_contexts,
)
from pipebridge.credentialreport import (
    build_credential_discovery_artifacts,
    render_discovery_markdown,
    suggest_secret_name,
)
from pipebridge.credentials import CredentialMap, MappedSecret, load_credential_map
from pipebridge.jenkinsclient import JenkinsAuth, JenkinsClient
from pipebridge.model import Span

_EXAMPLE_DIR = (
    Path(__file__).resolve().parent.parent / "examples" / "credential-discovery"
)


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


def _roundtrip_map(tmp_path: Path, proposed_map: dict) -> CredentialMap:
    p = tmp_path / "proposed.json"
    p.write_text(json.dumps(proposed_map, indent=2) + "\n", encoding="utf-8")
    return load_credential_map(p)


def test_secret_name_normalization_reserved_truncation_and_collisions() -> None:
    reserved: set[str] = {"existing_token"}
    assert suggest_secret_name("github_token", reserved) == ("JENKINS_GITHUB_TOKEN", False)
    assert suggest_secret_name("runner-key", reserved) == ("JENKINS_RUNNER_KEY", False)
    assert suggest_secret_name("pipebridge_x", reserved) == ("JENKINS_PIPEBRIDGE_X", False)
    assert suggest_secret_name("123-api", reserved) == ("CRED_123_API", False)
    assert suggest_secret_name("---", reserved) == ("CRED", False)
    assert suggest_secret_name("existing-token", reserved) == ("EXISTING_TOKEN_2", True)

    long_a = "A" * 110
    long_b = "A" * 105 + "B" * 5
    name_a, col_a = suggest_secret_name(long_a, reserved)
    name_b, col_b = suggest_secret_name(long_b, reserved)
    assert len(name_a) == 100 and col_a is False
    assert len(name_b) == 100 and name_b.endswith("_2") and col_b is True


def test_valid_proposals_existing_preservation_and_roundtrip(tmp_path: Path) -> None:
    existing = CredentialMap(entries={"deploy-token": MappedSecret("EXISTING_DEPLOY_TOKEN")})
    discovery = DiscoveryInventoryResult(
        jenkins_url="https://jenkins.example.com",
        jenkins_job="team-a/app",
        folder_context_searched=True,
        lookup_coverage="complete",
        contexts_queried=(
            ContextQueryOutcome(context_path="/job/team-a/job/app", status="ok"),
            ContextQueryOutcome(context_path="/job/team-a", status="ok", stores_queried=("folder",)),
            ContextQueryOutcome(context_path="/", status="ok", stores_queried=("system",)),
        ),
        records=(
            DiscoveredCredentialRecord(
                binding_id="cred-1",
                binding_type="string",
                credential_id="deploy-token",
                variable="DEPLOY_TOKEN",
                variables=("DEPLOY_TOKEN",),
                stage_name="Deploy",
                span=Span(5, 17),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "deploy-token", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-2",
                binding_type="string",
                credential_id="existing-deploy-token",
                variable="ALT",
                variables=("ALT",),
                stage_name="Deploy",
                span=Span(8, 17),
                source_path="vars/deploy.groovy",
                call_chain=("vars/deploy.groovy",),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential(
                        "/job/team-a", "folder", "_", "existing-deploy-token", "Secret text"
                    ),
                ),
            ),
        ),
    )

    artifacts = build_credential_discovery_artifacts(discovery, existing_map=existing)
    loaded = _roundtrip_map(tmp_path, artifacts.proposed_map)
    assert loaded.entries["deploy-token"].secret == "EXISTING_DEPLOY_TOKEN"
    assert loaded.entries["existing-deploy-token"].secret == "EXISTING_DEPLOY_TOKEN_2"
    assert artifacts.report_json["exit_code"] == 0
    assert artifacts.report_json["conversion_enabled"] is False
    assert artifacts.report_json["secrets_ready_implied"] is False
    assert artifacts.report_json["required_secrets"] == [
        "EXISTING_DEPLOY_TOKEN",
        "EXISTING_DEPLOY_TOKEN_2",
    ]
    assert "gh secret set EXISTING_DEPLOY_TOKEN" in artifacts.report_markdown
    assert "gh secret set EXISTING_DEPLOY_TOKEN_2" in artifacts.report_markdown
    assert "vars/deploy.groovy" in artifacts.report_markdown or "EXISTING_DEPLOY_TOKEN_2" in artifacts.report_markdown


def test_incompatible_types_unresolved_statuses_and_repeated_conflicting_ids(
    tmp_path: Path,
) -> None:
    discovery = DiscoveryInventoryResult(
        jenkins_url="https://jenkins.example.com",
        jenkins_job="team-a/app",
        folder_context_searched=True,
        lookup_coverage="incomplete",
        contexts_queried=(),
        records=(
            DiscoveredCredentialRecord(
                binding_id="cred-1",
                binding_type="string",
                credential_id="no-type",
                variable="A",
                variables=("A",),
                stage_name="S",
                span=Span(1, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(ContextQualifiedCredential("/", "system", "_", "no-type", None),),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-2",
                binding_type="string",
                credential_id="wrong-type",
                variable="B",
                variables=("B",),
                stage_name="S",
                span=Span(2, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential(
                        "/", "system", "_", "wrong-type", "Username with password"
                    ),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-3",
                binding_type="string",
                credential_id="dup-str",
                variable="C1",
                variables=("C1",),
                stage_name="S1",
                span=Span(3, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(ContextQualifiedCredential("/", "system", "_", "dup-str", "Secret text"),),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-4",
                binding_type="string",
                credential_id="dup-str",
                variable="C2",
                variables=("C2",),
                stage_name="S2",
                span=Span(4, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(ContextQualifiedCredential("/", "system", "_", "dup-str", "Secret text"),),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-5",
                binding_type="string",
                credential_id="conflict-id",
                variable="D1",
                variables=("D1",),
                stage_name="S3",
                span=Span(5, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "conflict-id", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-6",
                binding_type="file",
                credential_id="conflict-id",
                variable=None,
                variables=("D_FILE",),
                stage_name="S4",
                span=Span(6, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "conflict-id", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-7",
                binding_type="string",
                credential_id=None,
                variable=None,
                variables=(),
                stage_name="S5",
                span=Span(7, 1),
                source_path=None,
                call_chain=(),
                discovery_status="skipped",
                lookup_coverage="incomplete",
                candidates=(),
            ),
        ),
    )

    artifacts = build_credential_discovery_artifacts(discovery)
    loaded = _roundtrip_map(tmp_path, artifacts.proposed_map)
    assert list(loaded.entries) == ["dup-str"]
    assert loaded.entries["dup-str"].secret == "DUP_STR"

    recs = {r["binding_id"]: r for r in artifacts.report_json["credentials"]}
    assert recs["cred-1"]["mapping_status"] == "incompatible_type"
    assert recs["cred-2"]["mapping_status"] == "incompatible_type"
    assert recs["cred-3"]["mapping_status"] == "proposed"
    assert recs["cred-4"]["mapping_status"] == "proposed"
    assert recs["cred-5"]["mapping_status"] == "review_required"
    assert recs["cred-6"]["mapping_status"] == "unsupported_binding"
    assert recs["cred-7"]["mapping_status"] == "unresolved"


def test_markdown_escaping_for_untrusted_metadata() -> None:
    discovery = DiscoveryInventoryResult(
        jenkins_url="https://jenkins.example.com",
        jenkins_job="team|a/[click](https://evil.example)<tag>",
        folder_context_searched=True,
        lookup_coverage="complete",
        contexts_queried=(),
        records=(
            DiscoveredCredentialRecord(
                binding_id="cred-1",
                binding_type="string",
                credential_id="`id|with``ticks`",
                variable="V",
                variables=("V",),
                stage_name="Stage|1`s",
                span=Span(1, 1),
                source_path="vars/[helper](https://evil.example).groovy",
                call_chain=("vars/`helper`.groovy",),
                discovery_status="ambiguous",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential(
                        "/job/a",
                        "folder",
                        "_",
                        "`id|with``ticks`",
                        "Secret|text[link](https://evil.example)",
                        description="line1\nline2",
                    ),
                    ContextQualifiedCredential("/", "system", "_", "`id|with``ticks`", "Secret text"),
                ),
            ),
        ),
    )
    artifacts = build_credential_discovery_artifacts(discovery)
    md = artifacts.report_markdown
    # Embedded double backtick + leading/trailing backticks use a 3-backtick padded code span.
    assert "``` `id\\|with``ticks` ```" in md
    # Single backtick inside Stage|1`s uses a 2-backtick code span without backslash-backtick inside.
    assert "``Stage\\|1`s``" in md
    # Target context is inside a balanced code span; plain-text cells escape links.
    assert "`team\\|a/[click](https://evil.example)<tag>`" in md
    assert "Secret\\|text\\[link\\](https://evil.example)" in md


def test_coverage_check_conflicting_uses_and_existing_map_validation(tmp_path: Path) -> None:
    existing = CredentialMap(
        entries={
            "incompat-id": MappedSecret("VALID_INCOMPAT"),
            "invalid-id": MappedSecret("bad-name"),
            "col-a": MappedSecret("DUP_SECRET"),
            "col-b": MappedSecret("DUP_SECRET"),
        }
    )
    discovery = DiscoveryInventoryResult(
        jenkins_url="https://jenkins.example.com",
        jenkins_job="team-a/app",
        folder_context_searched=True,
        lookup_coverage="incomplete",
        contexts_queried=(),
        records=(
            # found status but incomplete coverage must NOT auto-propose
            DiscoveredCredentialRecord(
                binding_id="cred-1",
                binding_type="string",
                credential_id="inconsistent-cov",
                variable="A",
                variables=("A",),
                stage_name="S1",
                span=Span(1, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "inconsistent-cov", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-2",
                binding_type="string",
                credential_id="inconsistent-cov",
                variable="B",
                variables=("B",),
                stage_name="S2",
                span=Span(2, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="incomplete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "inconsistent-cov", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-3",
                binding_type="string",
                credential_id="found-incomplete",
                variable="C",
                variables=("C",),
                stage_name="S3",
                span=Span(3, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="incomplete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "found-incomplete", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-4",
                binding_type="string",
                credential_id="incompat-id",
                variable="D",
                variables=("D",),
                stage_name="S4",
                span=Span(4, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential(
                        "/", "system", "_", "incompat-id", "Username with password"
                    ),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-5",
                binding_type="string",
                credential_id="invalid-id",
                variable="E",
                variables=("E",),
                stage_name="S5",
                span=Span(5, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "invalid-id", "Secret text"),
                ),
            ),
            DiscoveredCredentialRecord(
                binding_id="cred-6",
                binding_type="string",
                credential_id="col-a",
                variable="F",
                variables=("F",),
                stage_name="S6",
                span=Span(6, 1),
                source_path=None,
                call_chain=(),
                discovery_status="found",
                lookup_coverage="complete",
                candidates=(
                    ContextQualifiedCredential("/", "system", "_", "col-a", "Secret text"),
                ),
            ),
        ),
    )

    artifacts = build_credential_discovery_artifacts(discovery, existing_map=existing)
    # Existing entries are preserved verbatim, and neither inconsistent-cov nor found-incomplete is added.
    assert set(artifacts.proposed_map["credentials"]) == {
        "incompat-id",
        "invalid-id",
        "col-a",
        "col-b",
    }
    _roundtrip_map(tmp_path, artifacts.proposed_map)
    assert artifacts.report_json["exit_code"] == 2

    recs = {r["binding_id"]: r for r in artifacts.report_json["credentials"]}
    assert recs["cred-1"]["mapping_status"] == "review_required"
    assert recs["cred-2"]["mapping_status"] == "review_required"
    assert recs["cred-3"]["mapping_status"] == "confirmation_required"
    assert recs["cred-4"]["mapping_status"] == "incompatible_type"
    assert recs["cred-5"]["mapping_status"] == "invalid_secret_name"
    assert recs["cred-6"]["mapping_status"] == "collision"


def test_reconcile_example_fixtures_and_expected_outputs(tmp_path: Path) -> None:
    jenkinsfile = (_EXAMPLE_DIR / "sample.Jenkinsfile").read_text(encoding="utf-8")
    existing = load_credential_map(_EXAMPLE_DIR / "existing-credential-map.json")
    analysis = analyze_source(jenkinsfile)

    root_domains = json.loads(
        (_EXAMPLE_DIR / "fixtures/root-system-domains.json").read_text(encoding="utf-8")
    )
    root_creds = json.loads(
        (_EXAMPLE_DIR / "fixtures/root-system-domain-default.json").read_text(encoding="utf-8")
    )
    folder_creds = json.loads(
        (_EXAMPLE_DIR / "fixtures/folder-team-a-domain-default.json").read_text(encoding="utf-8")
    )
    vault_creds = json.loads(
        (_EXAMPLE_DIR / "fixtures/external-provider-store.json").read_text(encoding="utf-8")
    )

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
        "/job/team-a/credentials/store/folder/domain/_/api/json": (200, _j(folder_creds)),
        "/credentials/api/json": (
            200,
            _j({"stores": [{"urlName": "system"}, {"urlName": "vault"}]}),
        ),
        "/credentials/store/system/api/json": (200, _j(root_domains)),
        "/credentials/store/system/domain/_/api/json": (200, _j(root_creds)),
        "/credentials/store/system/domain/prod-deploy/api/json": (
            200,
            _j({"credentials": []}),
        ),
        "/credentials/store/vault/api/json": (200, _j({"domains": [{"urlName": "_"}]})),
        "/credentials/store/vault/domain/_/api/json": (200, _j(vault_creds)),
    }

    with _mock_server(routes) as port:
        client = JenkinsClient(
            f"http://127.0.0.1:{port}", JenkinsAuth("u", "t"), allow_insecure_http=True
        )
        discovery = resolve_credential_contexts(
            analysis.credential_inventory,
            client,
            jenkins_job="team-a/restricted-sub/deploy-app",
        )

    artifacts = build_credential_discovery_artifacts(discovery, existing_map=existing)
    expected_map = json.loads(
        (_EXAMPLE_DIR / "expected/proposed-credential-map.json").read_text(encoding="utf-8")
    )
    assert artifacts.proposed_map == expected_map
    _roundtrip_map(tmp_path, artifacts.proposed_map)

    expected_report = json.loads(
        (_EXAMPLE_DIR / "expected/credential-discovery.json").read_text(encoding="utf-8")
    )
    # Compare key contract fields excluding ephemeral local mock port in jenkins_url.
    actual_report = dict(artifacts.report_json)
    actual_report["jenkins_url"] = expected_report["jenkins_url"]
    assert actual_report == expected_report
    assert render_discovery_markdown(actual_report) == (
        _EXAMPLE_DIR / "expected/credential-discovery.md"
    ).read_text(encoding="utf-8")
