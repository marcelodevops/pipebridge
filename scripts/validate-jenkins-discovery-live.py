#!/usr/bin/env python3
"""Opt-in live validation of `pipebridge discover-credentials` against disposable Jenkins.

Never run automatically in unit tests. Requires Podman (or Docker) locally.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent.parent
JENKINS_LIVE_DIR = REPO_ROOT / "scripts" / "jenkins-live"
IMAGE_TAG = "pipebridge-jenkins-live:2.541.3-lts-jdk17"

_ALLOWED_CRED_KEYS = ("id", "typeName", "description", "displayName", "fullName")
_ALLOWED_DOMAIN_KEYS = ("urlName", "name", "description")
_ALLOWED_STORE_KEYS = ("urlName", "displayName", "id")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, cwd=cwd, text=True, capture_output=True, check=check)


def _wait_for_jenkins(base_url: str, ready_file: Path, timeout_sec: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if ready_file.exists():
            try:
                with urllib.request.urlopen(f"{base_url}/login", timeout=2.0) as resp:
                    if resp.status == 200:
                        return
            except (urllib.error.URLError, TimeoutError, OSError):
                pass
        time.sleep(1.0)
    raise RuntimeError(f"Jenkins did not become ready within {timeout_sec}s")


def _get_json(url: str, username: str, token: str) -> tuple[int, dict | None]:
    creds = base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {creds}"})
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, None


def _sanitize_snapshot(kind: str, payload: dict | None, forbidden: list[str]) -> str:
    """Filter live API payload to allowlisted metadata and verify no secret leakage."""
    if not isinstance(payload, dict):
        raise ValueError(f"expected dict payload for {kind}")
    out: dict = {}
    if kind == "stores":
        raw = payload.get("stores")
        if isinstance(raw, dict):
            out["stores"] = {
                k: {ak: v[ak] for ak in _ALLOWED_STORE_KEYS if ak in v}
                for k, v in raw.items()
                if isinstance(v, dict)
            }
        elif isinstance(raw, list):
            out["stores"] = [
                {ak: v[ak] for ak in _ALLOWED_STORE_KEYS if ak in v}
                for v in raw
                if isinstance(v, dict)
            ]
        else:
            raise ValueError("unexpected stores shape")
    elif kind == "domains":
        raw = payload.get("domains")
        if isinstance(raw, dict):
            out["domains"] = {
                k: {ak: v[ak] for ak in _ALLOWED_DOMAIN_KEYS if ak in v}
                for k, v in raw.items()
                if isinstance(v, dict)
            }
        elif isinstance(raw, list):
            out["domains"] = [
                {ak: v[ak] for ak in _ALLOWED_DOMAIN_KEYS if ak in v}
                for v in raw
                if isinstance(v, dict)
            ]
        else:
            raise ValueError("unexpected domains shape")
    elif kind == "credentials":
        raw = payload.get("credentials")
        if not isinstance(raw, list):
            raise ValueError("unexpected credentials shape")
        out["credentials"] = [
            {ak: item[ak] for ak in _ALLOWED_CRED_KEYS if ak in item}
            for item in raw
            if isinstance(item, dict)
        ]
    else:
        raise ValueError(f"unknown snapshot kind: {kind}")

    rendered = json.dumps(out, indent=2) + "\n"
    for marker in forbidden:
        if marker and marker in rendered:
            raise AssertionError(f"forbidden secret/token marker leaked in {kind} snapshot")
    return rendered


def _copy_source_for_wheel(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for fname in ("pyproject.toml", "README.md", "LICENSE"):
        src_file = REPO_ROOT / fname
        if src_file.is_file():
            shutil.copy2(src_file, dst / fname)
    shutil.copytree(REPO_ROOT / "src", dst / "src")


def main() -> int:
    parser = argparse.ArgumentParser(description="Live Jenkins validation for pipebridge discover-credentials")
    parser.add_argument("--runtime", choices=["podman", "docker"], default="podman")
    parser.add_argument("--skip-build", action="store_true", help="reuse existing container image")
    parser.add_argument("--dump-sanitized-dir", default=None, help="optional directory to save sanitized live API snapshots")
    args = parser.parse_args()

    runtime = shutil.which(args.runtime)
    if runtime is None:
        print(f"ERROR: container runtime {args.runtime!r} not found", file=sys.stderr)
        return 1

    if not args.skip_build:
        print(f"==> Building disposable Jenkins image {IMAGE_TAG}")
        subprocess.run(
            [runtime, "build", "-t", IMAGE_TAG, "-f", str(JENKINS_LIVE_DIR / "Containerfile"), str(JENKINS_LIVE_DIR)],
            check=True,
        )

    container_name = f"pb-jenkins-live-{os.getpid()}"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}/jenkins"

    def _on_signal(signum, _frame):
        raise SystemExit(128 + signum)

    prev_sigint = signal.signal(signal.SIGINT, _on_signal)
    prev_sigterm = signal.signal(signal.SIGTERM, _on_signal)

    exit_code = 1
    container_started = False
    with tempfile.TemporaryDirectory(prefix="pb-jenkins-live-") as tmp_str:
        tmp = Path(tmp_str)
        jenkins_home = tmp / "jenkins_home"
        bootstrap_dir = tmp / "bootstrap"
        init_dir = jenkins_home / "init.groovy.d"
        src_copy = tmp / "src_copy"
        wheel_dir = tmp / "wheel"
        venv_dir = tmp / "venv"
        work_dir = tmp / "work"
        for d in (jenkins_home, bootstrap_dir, init_dir, wheel_dir, work_dir):
            d.mkdir(parents=True, exist_ok=True)
        shutil.copy2(JENKINS_LIVE_DIR / "init.groovy", init_dir / "01-bootstrap.groovy")

        try:
            print(f"==> Starting disposable Jenkins container on {base_url}")
            jenkins_opts = (
                "--prefix=/jenkins "
                "--accessLoggerClassName=winstone.accesslog.SimpleAccessLogger "
                "--simpleAccessLogger.format=combined "
                "--simpleAccessLogger.file=/var/jenkins_bootstrap/access.log"
            )
            subprocess.run(
                [
                    runtime,
                    "run",
                    "-d",
                    "--rm",
                    "--name",
                    container_name,
                    "-p",
                    f"127.0.0.1:{port}:8080",
                    "-v",
                    f"{jenkins_home}:/var/jenkins_home",
                    "-v",
                    f"{bootstrap_dir}:/var/jenkins_bootstrap",
                    "-e",
                    "JAVA_OPTS=-Djenkins.install.runSetupWizard=false",
                    "-e",
                    f"JENKINS_OPTS={jenkins_opts}",
                    IMAGE_TAG,
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            container_started = True

            _wait_for_jenkins(base_url, bootstrap_dir / "ready", timeout_sec=120.0)
            print("==> Disposable Jenkins is ready")

            admin_auth_file = bootstrap_dir / "admin-auth.json"
            disc_auth_file = bootstrap_dir / "discoverer-auth.json"
            admin_auth = json.loads(admin_auth_file.read_text(encoding="utf-8"))
            disc_auth = json.loads(disc_auth_file.read_text(encoding="utf-8"))
            forbidden_markers = [admin_auth["api_token"], disc_auth["api_token"], "secret-val-"]

            # Inspect actual Credentials Plugin API payloads (before discovery window)
            st_root, payload_root = _get_json(f"{base_url}/credentials/api/json?tree=stores[displayName,urlName]", admin_auth["username"], admin_auth["api_token"])
            st_dom, payload_dom = _get_json(f"{base_url}/credentials/store/system/api/json?tree=domains[urlName,name,description]", admin_auth["username"], admin_auth["api_token"])
            st_cred, payload_cred = _get_json(f"{base_url}/credentials/store/system/domain/_/api/json?tree=credentials[id,typeName,description,displayName,fullName]", admin_auth["username"], admin_auth["api_token"])
            st_folder, payload_folder = _get_json(f"{base_url}/job/team-a/credentials/store/folder/domain/_/api/json?tree=credentials[id,typeName,description,displayName,fullName]", admin_auth["username"], admin_auth["api_token"])
            st_empty, payload_empty = _get_json(f"{base_url}/job/team-a/job/empty-folder/credentials/api/json?tree=stores[displayName,urlName]", admin_auth["username"], admin_auth["api_token"])
            st_restr, _ = _get_json(f"{base_url}/job/team-a/job/restricted-sub/credentials/api/json?tree=stores[displayName,urlName]", disc_auth["username"], disc_auth["api_token"])
            print(
                f"==> Observed live API statuses: root={st_root}, domains={st_dom}, "
                f"sys_creds={st_cred}, folder_creds={st_folder}, empty_folder={st_empty}, "
                f"discoverer_restricted_sub={st_restr}"
            )

            sanitized_snapshots = {
                "live-root-stores.json": _sanitize_snapshot("stores", payload_root, forbidden_markers),
                "live-system-domains.json": _sanitize_snapshot("domains", payload_dom, forbidden_markers),
                "live-system-domain-default.json": _sanitize_snapshot("credentials", payload_cred, forbidden_markers),
                "live-folder-team-a-domain-default.json": _sanitize_snapshot("credentials", payload_folder, forbidden_markers),
                "live-empty-folder-stores.json": _sanitize_snapshot("stores", payload_empty, forbidden_markers),
            }

            # Build wheel from a temporary source copy (leaves checkout untouched)
            print("==> Building and installing Pipebridge wheel in fresh venv")
            _copy_source_for_wheel(src_copy)
            _run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(wheel_dir), str(src_copy)])
            wheel_path = next(wheel_dir.glob("pipebridge-*.whl"))
            _run([sys.executable, "-m", "venv", str(venv_dir)])
            _run([str(venv_dir / "bin" / "pip"), "install", "--quiet", str(wheel_path)])
            pb_bin = str(venv_dir / "bin" / "pipebridge")

            clean_env = dict(os.environ)
            clean_env.pop("PYTHONPATH", None)
            clean_env.pop("PIPEBRIDGE_JENKINS_USER", None)
            clean_env.pop("PIPEBRIDGE_JENKINS_API_TOKEN", None)
            clean_env.pop("JENKINS_USER", None)
            clean_env.pop("JENKINS_API_TOKEN", None)

            existing_map = work_dir / "existing-map.json"
            existing_map.write_text('{"schema_version": 1, "credentials": {"deploy-token": {"secret": "EXISTING_DEPLOY_TOKEN"}}}\n', encoding="utf-8")

            # Mark start of discovery-only access log window
            access_log_path = bootstrap_dir / "access.log"
            log_offset = access_log_path.stat().st_size if access_log_path.exists() else 0

            # Scenario 1: Complete discovery (admin on team-a/deploy-app) -> exit 0
            jf_clean = work_dir / "Clean.Jenkinsfile"
            jf_clean.write_text(
                """pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) { sh 'echo 1' }
                withCredentials([string(credentialsId: 'folder-secret', variable: 'FOLDER_SECRET')]) { sh 'echo 2' }
                withCredentials([string(credentialsId: 'existing-deploy-token', variable: 'ALT_TOKEN')]) { sh 'echo 3' }
            }
        }
    }
}
""",
                encoding="utf-8",
            )
            out1 = work_dir / "out-clean"
            r1 = _run(
                [
                    pb_bin, "discover-credentials", str(jf_clean),
                    "--jenkins-url", base_url, "--jenkins-job", "team-a/deploy-app",
                    "--jenkins-auth-file", str(admin_auth_file),
                    "--credential-map", str(existing_map),
                    "--allow-insecure-http", "--output", str(out1), "--format", "json",
                ],
                env=clean_env, cwd=work_dir, check=False,
            )
            assert r1.returncode == 0, f"Scenario 1 failed ({r1.returncode}): {r1.stderr}\n{r1.stdout}"
            d1 = json.loads(r1.stdout)
            assert d1["exit_code"] == 0 and d1["lookup_coverage"] == "complete" and d1["conversion_enabled"] is False
            pm1 = json.loads((out1 / "proposed-credential-map.json").read_text(encoding="utf-8"))
            assert pm1["credentials"] == {
                "deploy-token": {"secret": "EXISTING_DEPLOY_TOKEN"},
                "folder-secret": {"secret": "FOLDER_SECRET"},
                "existing-deploy-token": {"secret": "EXISTING_DEPLOY_TOKEN_2"},
            }
            print("Scenario 1 PASSED: complete root+folder discovery (exit 0)")

            # Scenario 2: Duplicates + unsupported bindings + missing -> exit 2
            jf_full = work_dir / "Full.Jenkinsfile"
            jf_full.write_text(
                """pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'shared-api-key', variable: 'S1')]) { sh 'echo 1' }
                withCredentials([string(credentialsId: 'domain-dup-id', variable: 'S2')]) { sh 'echo 2' }
                withCredentials([string(credentialsId: 'absent-cred', variable: 'S3')]) { sh 'echo 3' }
                withCredentials([usernamePassword(credentialsId: 'docker-hub', usernameVariable: 'DU', passwordVariable: 'DP')]) { sh 'echo 4' }
                withCredentials([file(credentialsId: 'kubeconfig-file', variable: 'KF')]) { sh 'echo 5' }
                withCredentials([sshUserPrivateKey(credentialsId: 'ssh-deploy-key', keyFileVariable: 'SK', usernameVariable: 'SU')]) { sh 'echo 6' }
            }
        }
    }
}
""",
                encoding="utf-8",
            )
            out2 = work_dir / "out-full"
            r2 = _run(
                [
                    pb_bin, "discover-credentials", str(jf_full),
                    "--jenkins-url", base_url, "--jenkins-job", "team-a/deploy-app",
                    "--jenkins-auth-file", str(admin_auth_file),
                    "--allow-insecure-http", "--output", str(out2), "--format", "json",
                ],
                env=clean_env, cwd=work_dir, check=False,
            )
            assert r2.returncode == 2, f"Scenario 2 failed ({r2.returncode}): {r2.stderr}"
            d2 = json.loads(r2.stdout)
            by_id2 = {c["credential_id"]: c for c in d2["credentials"]}
            assert by_id2["shared-api-key"]["discovery_status"] == "ambiguous"
            assert by_id2["domain-dup-id"]["discovery_status"] == "ambiguous"
            assert by_id2["absent-cred"]["discovery_status"] == "not_found"
            assert by_id2["docker-hub"]["binding_translation_status"] == "unsupported" and by_id2["docker-hub"]["variables"] == ["DU", "DP"]
            assert by_id2["kubeconfig-file"]["binding_translation_status"] == "unsupported" and by_id2["kubeconfig-file"]["variables"] == ["KF"]
            assert by_id2["ssh-deploy-key"]["binding_translation_status"] == "unsupported" and by_id2["ssh-deploy-key"]["variables"] == ["SK", "SU"]
            print("Scenario 2 PASSED: duplicates, unsupported bindings, verified not_found (exit 2)")

            # Scenario 3: Restricted discoverer on team-a/restricted-sub -> incomplete coverage (exit 2)
            jf_restr = work_dir / "Restricted.Jenkinsfile"
            jf_restr.write_text(
                """pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'folder-secret', variable: 'FS')]) { sh 'echo 1' }
                withCredentials([string(credentialsId: 'restricted-only-secret', variable: 'RS')]) { sh 'echo 2' }
            }
        }
    }
}
""",
                encoding="utf-8",
            )
            out3 = work_dir / "out-restr"
            r3 = _run(
                [
                    pb_bin, "discover-credentials", str(jf_restr),
                    "--jenkins-url", base_url, "--jenkins-job", "team-a/restricted-sub",
                    "--jenkins-auth-file", str(disc_auth_file),
                    "--allow-insecure-http", "--output", str(out3), "--format", "json",
                ],
                env=clean_env, cwd=work_dir, check=False,
            )
            assert r3.returncode == 2, f"Scenario 3 failed ({r3.returncode}): {r3.stderr}"
            d3 = json.loads(r3.stdout)
            by_id3 = {c["credential_id"]: c for c in d3["credentials"]}
            assert d3["lookup_coverage"] == "incomplete"
            assert by_id3["folder-secret"]["discovery_status"] == "incomplete_coverage"
            assert by_id3["restricted-only-secret"]["discovery_status"] == "inaccessible"
            print("Scenario 3 PASSED: restricted folder 403 -> incomplete_coverage & inaccessible (exit 2)")

            # Scenario 4: Non-existent job -> 404 -> incomplete coverage (exit 2)
            r4 = _run(
                [
                    pb_bin, "discover-credentials", str(jf_clean),
                    "--jenkins-url", base_url, "--jenkins-job", "team-a/does-not-exist",
                    "--jenkins-auth-file", str(admin_auth_file),
                    "--allow-insecure-http", "--format", "json",
                ],
                env=clean_env, cwd=work_dir, check=False,
            )
            assert r4.returncode == 2
            d4 = json.loads(r4.stdout)
            assert d4["lookup_coverage"] == "incomplete"
            print("Scenario 4 PASSED: non-existent job 404 -> incomplete coverage (exit 2)")

            # Scenario 5: Verified empty folder (team-a/empty-folder) -> complete coverage, not_found (exit 2)
            jf_empty = work_dir / "Empty.Jenkinsfile"
            jf_empty.write_text(
                "pipeline { agent any stages { stage('S') { steps { withCredentials([string(credentialsId: 'absent-in-empty', variable: 'X')]) { sh 'echo 1' } } } } }\n",
                encoding="utf-8",
            )
            r_empty = _run(
                [
                    pb_bin, "discover-credentials", str(jf_empty),
                    "--jenkins-url", base_url, "--jenkins-job", "team-a/empty-folder",
                    "--jenkins-auth-file", str(admin_auth_file),
                    "--allow-insecure-http", "--format", "json",
                ],
                env=clean_env, cwd=work_dir, check=False,
            )
            assert r_empty.returncode == 2
            d_empty = json.loads(r_empty.stdout)
            assert d_empty["lookup_coverage"] == "complete"
            assert d_empty["credentials"][0]["discovery_status"] == "not_found"
            print("Scenario 5 PASSED: verified empty folder -> complete coverage & not_found (exit 2)")

            # Scenario 6: Invalid token -> 401 -> exit 1, no artifacts
            bad_env = dict(clean_env, PIPEBRIDGE_JENKINS_USER="admin", PIPEBRIDGE_JENKINS_API_TOKEN="bad-token-xyz")
            out5 = work_dir / "out-bad"
            r5 = _run(
                [
                    pb_bin, "discover-credentials", str(jf_clean),
                    "--jenkins-url", base_url, "--allow-insecure-http", "--output", str(out5),
                ],
                env=bad_env, cwd=work_dir, check=False,
            )
            assert r5.returncode == 1 and not out5.exists()
            assert "bad-token-xyz" not in r5.stderr
            print("Scenario 6 PASSED: invalid token 401 -> exit 1, no artifacts")

            # Scenario 7: Verify isolated discovery access-log window has >=1 credential GETs and zero writes/leaks
            window_bytes = access_log_path.read_bytes()[log_offset:]
            window_text = window_bytes.decode("utf-8", errors="replace")
            cred_lines = [ln for ln in window_text.splitlines() if "/credentials" in ln]
            assert cred_lines, "expected at least one Pipebridge credential request in discovery access-log window"
            for line in cred_lines:
                assert '"GET ' in line, f"Non-GET request to credentials endpoint: {line}"

            for p in work_dir.rglob("*"):
                if p.is_file() and p.parent.name.startswith("out-"):
                    txt = p.read_text(encoding="utf-8")
                    for marker in forbidden_markers:
                        assert marker not in txt, f"Sensitive marker leaked into {p}"
            for res in (r1, r2, r3, r4, r_empty, r5):
                for marker in forbidden_markers:
                    assert marker not in res.stdout and marker not in res.stderr

            if args.dump_sanitized_dir:
                dump_dir = Path(args.dump_sanitized_dir)
                dump_dir.mkdir(parents=True, exist_ok=True)
                for fname, content in sanitized_snapshots.items():
                    (dump_dir / fname).write_text(content, encoding="utf-8")

            print(f"Scenario 7 PASSED: {len(cred_lines)} GET-only credential requests verified; zero auth/secret leakage")
            print("\nALL LIVE JENKINS VALIDATION SCENARIOS PASSED")
            exit_code = 0
        except Exception:
            if container_started:
                logs = subprocess.run([runtime, "logs", "--tail", "80", container_name], capture_output=True, text=True, check=False)
                if logs.stdout or logs.stderr:
                    print("--- Container logs (tail) ---", file=sys.stderr)
                    print(logs.stdout[-4000:], file=sys.stderr)
                    print(logs.stderr[-2000:], file=sys.stderr)
            raise
        finally:
            signal.signal(signal.SIGINT, prev_sigint)
            signal.signal(signal.SIGTERM, prev_sigterm)
            if container_started:
                rm_res = subprocess.run(
                    [runtime, "rm", "-f", container_name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                inspect_res = subprocess.run(
                    [runtime, "inspect", container_name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if rm_res.returncode != 0 or inspect_res.returncode == 0:
                    print(
                        f"ERROR: failed to dispose disposable Jenkins container {container_name!r}: "
                        f"{rm_res.stderr.strip()}",
                        file=sys.stderr,
                    )
                    exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
