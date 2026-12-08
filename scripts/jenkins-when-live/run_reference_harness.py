#!/usr/bin/env python3
"""Opt-in disposable Jenkins reference harness for bounded `when` semantics.

Never run automatically by pytest. Requires Podman or Docker locally.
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

HARNESS_DIR = Path(__file__).resolve().parent
REPO_ROOT = HARNESS_DIR.parent.parent
IMAGE_TAG = "pipebridge-jenkins-when-live:2.541.3-lts-jdk17"

TRACKED_PLUGINS = (
    "workflow-aggregator",
    "pipeline-model-definition",
    "pipeline-model-api",
    "pipeline-model-extensions",
    "pipeline-stage-step",
    "pipeline-rest-api",
    "workflow-cps",
    "workflow-job",
    "workflow-durable-task-step",
    "workflow-basic-steps",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _auth_header(username: str, token: str) -> str:
    creds = base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
    return f"Basic {creds}"


def _http_get_json(url: str, username: str, token: str) -> tuple[int, dict, dict[str, str]]:
    req = urllib.request.Request(url, headers={"Authorization": _auth_header(username, token)})
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, json.loads(resp.read().decode("utf-8")), headers


def _http_get_text(url: str, username: str, token: str) -> str:
    req = urllib.request.Request(url, headers={"Authorization": _auth_header(username, token)})
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _trigger_build(base_url: str, job_name: str, username: str, token: str) -> str:
    crumb_status, crumb_data, _ = _http_get_json(
        f"{base_url}/crumbIssuer/api/json", username, token
    )
    if crumb_status != 200:
        raise RuntimeError(f"Failed to fetch Jenkins crumb: HTTP {crumb_status}")
    headers = {
        "Authorization": _auth_header(username, token),
        crumb_data["crumbRequestField"]: crumb_data["crumb"],
    }
    req = urllib.request.Request(
        f"{base_url}/job/{job_name}/build", data=b"", headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        if resp.status not in (200, 201):
            raise RuntimeError(f"Failed to trigger {job_name}: HTTP {resp.status}")
        return resp.headers.get("Location", "")


def _wait_for_jenkins(base_url: str, ready_file: Path, timeout_sec: float = 150.0) -> None:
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


def _wait_for_build(
    base_url: str, job_name: str, username: str, token: str, timeout_sec: float = 180.0
) -> tuple[int, dict]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            _status, job_data, _ = _http_get_json(
                f"{base_url}/job/{job_name}/api/json", username, token
            )
            last_build = job_data.get("lastBuild")
            if isinstance(last_build, dict) and last_build.get("number"):
                num = int(last_build["number"])
                _b_status, build_data, _ = _http_get_json(
                    f"{base_url}/job/{job_name}/{num}/api/json", username, token
                )
                if not build_data.get("building", True) and build_data.get("result") is not None:
                    return num, build_data
        except urllib.error.HTTPError:
            pass
        time.sleep(1.5)
    raise RuntimeError(f"Build for {job_name} did not complete within {timeout_sec}s")


def _build_fresh_wheel_venv(tmp_root: Path) -> tuple[Path, Path]:
    src_copy = tmp_root / "pipebridge-src"
    src_copy.mkdir(parents=True, exist_ok=True)
    for fname in ("pyproject.toml", "README.md", "LICENSE"):
        src_file = REPO_ROOT / fname
        if src_file.is_file():
            shutil.copy2(src_file, src_copy / fname)
    shutil.copytree(REPO_ROOT / "src", src_copy / "src")

    dist_dir = tmp_root / "dist"
    venv_dir = tmp_root / "venv"
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", str(src_copy), "--no-deps", "-w", str(dist_dir)],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    wheels = list(dist_dir.glob("pipebridge-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"Expected 1 wheel in {dist_dir}, found {wheels}")
    subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True, timeout=60)
    pip_bin = venv_dir / "bin" / "pip"
    subprocess.run(
        [str(pip_bin), "install", "-q", str(wheels[0])],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return venv_dir / "bin" / "pipebridge", venv_dir / "bin" / "python"


def _eval_with_pipebridge_script(
    python_bin: Path,
    eval_script: Path,
    ast_obj: dict,
    env_vars: dict[str, str],
    tmp_root: Path,
    idx: int,
) -> bool:
    gh_out = tmp_root / f"pb_out_{idx}.txt"
    clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_OUTPUT": str(gh_out)}
    clean_env.update(env_vars)
    proc = subprocess.run(
        [str(python_bin), str(eval_script), json.dumps(ast_obj, separators=(",", ":"))],
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _ = proc
    line = gh_out.read_text(encoding="utf-8").strip()
    if line == "run=true":
        return True
    if line == "run=false":
        return False
    raise RuntimeError(f"Unexpected GITHUB_OUTPUT line: {line!r}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Disposable Jenkins reference harness for bounded `when` semantics"
    )
    parser.add_argument("--runtime", choices=["podman", "docker"], default="podman")
    parser.add_argument("--skip-build", action="store_true", help="reuse existing container image")
    args = parser.parse_args()

    runtime = shutil.which(args.runtime)
    if runtime is None:
        print(f"ERROR: container runtime {args.runtime!r} not found", file=sys.stderr)
        return 1

    if not args.skip_build:
        print(f"==> Building disposable Jenkins image {IMAGE_TAG}")
        subprocess.run(
            [runtime, "build", "-t", IMAGE_TAG, "-f", str(HARNESS_DIR / "Containerfile"), str(HARNESS_DIR)],
            check=True,
            timeout=300,
        )

    tmp_root = Path(tempfile.mkdtemp(prefix="pb-when-ref-"))
    jenkins_home = tmp_root / "jenkins_home"
    bootstrap_dir = tmp_root / "bootstrap"
    jenkins_home.mkdir()
    bootstrap_dir.mkdir()
    container_name = f"pb-jenkins-when-ref-{os.getpid()}"
    container_launch_attempted = False
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}/jenkins"

    def cleanup() -> list[str]:
        errors: list[str] = []
        if container_launch_attempted:
            rm_detail = ""
            try:
                rm_proc = subprocess.run(
                    [runtime, "rm", "-f", container_name],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if rm_proc.returncode != 0:
                    rm_detail = f" (rm rc={rm_proc.returncode}: {rm_proc.stderr.strip()})"
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(f"container removal error for {container_name}: {exc}")

            try:
                ps_check = subprocess.run(
                    [
                        runtime,
                        "ps",
                        "-a",
                        "--filter",
                        f"name=^{container_name}$",
                        "--format",
                        "{{.Names}}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if ps_check.returncode != 0:
                    errors.append(
                        f"container absence check failed: rc={ps_check.returncode} {ps_check.stderr.strip()}"
                    )
                elif container_name in ps_check.stdout.splitlines():
                    errors.append(
                        f"disposable container still present after removal: {container_name}{rm_detail}"
                    )
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(f"container absence verification error: {exc}")

        if tmp_root.exists():
            try:
                shutil.rmtree(tmp_root, ignore_errors=False)
            except OSError as exc:
                errors.append(f"failed to remove temporary directory {tmp_root}: {exc}")
            if tmp_root.exists():
                errors.append(f"temporary directory still exists after removal: {tmp_root}")
        return errors

    def handle_signal(signum, _frame) -> None:
        cleanup()
        raise SystemExit(128 + signum)

    prev_int = signal.signal(signal.SIGINT, handle_signal)
    prev_term = signal.signal(signal.SIGTERM, handle_signal)

    try:
        # 1. Build/install fresh wheel outside checkout with PYTHONPATH unset
        print("==> Installing Pipebridge wheel in fresh isolated venv")
        pb_cli, venv_py = _build_fresh_wheel_venv(tmp_root)
        env_no_py = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        ver_proc = subprocess.run(
            [str(pb_cli), "--version"],
            env=env_no_py,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        print(f"Installed CLI: {ver_proc.stdout.strip()}")

        # Generate Pipebridge `scripts/pipebridge_when.py` using the installed wheel
        sample_dir = tmp_root / "pb_sample"
        sample_dir.mkdir()
        (sample_dir / "Jenkinsfile").write_text(
            "pipeline {\n  agent any\n  stages {\n"
            "    stage('S') { when { environment name: 'A', value: '1' } steps { sh 'echo 1' } }\n"
            "  }\n}\n",
            encoding="utf-8",
        )
        subprocess.run(
            [str(pb_cli), "convert", "Jenkinsfile", "--output", "out"],
            cwd=sample_dir,
            env=env_no_py,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        eval_script = sample_dir / "out" / "scripts" / "pipebridge_when.py"
        if not eval_script.is_file():
            raise RuntimeError("Installed Pipebridge wheel did not emit scripts/pipebridge_when.py")

        # 2. Start disposable loopback-only Jenkins container
        print(f"==> Starting disposable Jenkins container {container_name} on 127.0.0.1:{port}")
        container_launch_attempted = True
        subprocess.run(
            [
                runtime,
                "run",
                "-d",
                "--name",
                container_name,
                "-p",
                f"127.0.0.1:{port}:8080",
                "-e",
                "JENKINS_OPTS=--prefix=/jenkins",
                "-e",
                "JAVA_OPTS=-Djenkins.install.runSetupWizard=false",
                "-v",
                f"{jenkins_home}:/var/jenkins_home",
                "-v",
                f"{bootstrap_dir}:/var/jenkins_bootstrap",
                "-v",
                f"{HARNESS_DIR / 'init.groovy'}:/usr/share/jenkins/ref/init.groovy.d/init.groovy:ro",
                IMAGE_TAG,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )

        _wait_for_jenkins(base_url, bootstrap_dir / "ready", timeout_sec=150.0)
        auth_data = json.loads((bootstrap_dir / "auth.json").read_text(encoding="utf-8"))
        username = auth_data["admin"]["username"]
        token = auth_data["admin"]["token"]

        # Record exact resolved Jenkins and plugin versions (filtered)
        _, _root_api, root_headers = _http_get_json(f"{base_url}/api/json", username, token)
        jenkins_version = root_headers.get("x-jenkins", "unknown")
        _, plugin_api, _ = _http_get_json(
            f"{base_url}/pluginManager/api/json?depth=1", username, token
        )
        resolved_plugins = {
            p["shortName"]: p["version"]
            for p in plugin_api.get("plugins", [])
            if p.get("shortName") in TRACKED_PLUGINS
        }
        print(f"Jenkins version: {jenkins_version}")
        print(f"Tracked plugins: {json.dumps(resolved_plugins, sort_keys=True)}")

        # 3. Execute both reference Jenkins jobs
        _trigger_build(base_url, "when-semantics-and-isolation", username, token)
        sem_num, sem_build = _wait_for_build(
            base_url, "when-semantics-and-isolation", username, token
        )
        _, sem_wf, _ = _http_get_json(
            f"{base_url}/job/when-semantics-and-isolation/{sem_num}/wfapi/describe",
            username,
            token,
        )
        sem_log = _http_get_text(
            f"{base_url}/job/when-semantics-and-isolation/{sem_num}/consoleText",
            username,
            token,
        )
        if sem_build.get("result") != "SUCCESS":
            raise RuntimeError(f"when-semantics-and-isolation failed: {sem_build.get('result')}")

        _trigger_build(base_url, "when-parallel-and-matrix", username, token)
        pm_num, pm_build = _wait_for_build(
            base_url, "when-parallel-and-matrix", username, token
        )
        _, pm_wf, _ = _http_get_json(
            f"{base_url}/job/when-parallel-and-matrix/{pm_num}/wfapi/describe",
            username,
            token,
        )
        pm_log = _http_get_text(
            f"{base_url}/job/when-parallel-and-matrix/{pm_num}/consoleText",
            username,
            token,
        )
        if pm_build.get("result") != "SUCCESS":
            raise RuntimeError(f"when-parallel-and-matrix failed: {pm_build.get('result')}")

        sem_stages = {s["name"]: s["status"] for s in sem_wf.get("stages", [])}
        pm_stages = {s["name"]: s["status"] for s in pm_wf.get("stages", [])}

        # 4. Differential comparison: Jenkins observed vs Pipebridge evaluator
        base_env = {
            "EMPTY_VAR": "",
            "LITERAL_FALSE": "false",
            "LITERAL_ZERO": "0",
            "LITERAL_TRUE": "true",
            "LITERAL_NULL": "null",
            "LOWER_CASE_VAR": "ExactCase",
            "OVERRIDE_VAR": "pipeline_val",
            "MUTATE_VAR": "before",
            "RUN_SKIP": "no",
        }

        cases = [
            (
                "unset_matches_empty",
                "UnsetMatchesEmpty",
                "MARKER_UNSET_IS_EMPTY",
                {"op": "env", "name": "UNSET_VAR", "value": ""},
                base_env,
                True,
            ),
            (
                "empty_matches_empty",
                "EmptyMatchesEmpty",
                "MARKER_EMPTY_IS_EMPTY",
                {"op": "env", "name": "EMPTY_VAR", "value": ""},
                base_env,
                True,
            ),
            (
                "unset_not_null_literal",
                "UnsetNotNullLiteral",
                "MARKER_UNSET_IS_NULL",
                {"op": "env", "name": "UNSET_VAR", "value": "null"},
                base_env,
                False,
            ),
            (
                "empty_not_null_literal",
                "EmptyNotNullLiteral",
                "MARKER_EMPTY_IS_NULL",
                {"op": "env", "name": "EMPTY_VAR", "value": "null"},
                base_env,
                False,
            ),
            (
                "case_insensitive_name_exact_value",
                "CaseInsensitiveNameExactValue",
                "MARKER_CASE_NAME_EXACT_VALUE",
                {"op": "env", "name": "lower_case_var", "value": "ExactCase"},
                base_env,
                True,
            ),
            (
                "case_sensitive_value_mismatch",
                "CaseSensitiveValueMismatch",
                "MARKER_CASE_VALUE_MISMATCH",
                {"op": "env", "name": "LOWER_CASE_VAR", "value": "exactcase"},
                base_env,
                False,
            ),
            (
                "literal_scalars",
                "LiteralScalars",
                "MARKER_LITERAL_SCALARS",
                {
                    "op": "allOf",
                    "conditions": [
                        {"op": "env", "name": "LITERAL_FALSE", "value": "false"},
                        {"op": "env", "name": "LITERAL_ZERO", "value": "0"},
                        {"op": "env", "name": "LITERAL_TRUE", "value": "true"},
                        {"op": "env", "name": "LITERAL_NULL", "value": "null"},
                    ],
                },
                base_env,
                True,
            ),
            (
                "combinators_and_implicit_allof",
                "CombinatorsAndImplicitAllOf",
                "MARKER_COMBINATORS",
                {
                    "op": "allOf",
                    "conditions": [
                        {"op": "env", "name": "LITERAL_TRUE", "value": "true"},
                        {
                            "op": "anyOf",
                            "conditions": [
                                {"op": "env", "name": "MISSING", "value": "x"},
                                {"op": "not", "condition": {"op": "env", "name": "RUN_SKIP", "value": "yes"}},
                            ],
                        },
                    ],
                },
                base_env,
                True,
            ),
            (
                "stage_env_overrides_pipeline_env",
                "StageEnvOverridesPipelineEnv",
                "MARKER_STAGE_OVERRIDE",
                {"op": "env", "name": "OVERRIDE_VAR", "value": "stage_val"},
                {**base_env, "OVERRIDE_VAR": "stage_val"},
                True,
            ),
            (
                "false_sequential_stage_skipped",
                "SkippedFalseStage",
                "MARKER_SKIPPED_FALSE_STAGE",
                {"op": "env", "name": "RUN_SKIP", "value": "yes"},
                base_env,
                False,
            ),
        ]

        print("==> Differential condition comparison:")
        mismatches = []
        inconclusive = []
        for idx, (cid, stage_name, marker, ast_obj, env_snap, expected_exec) in enumerate(cases):
            jenkins_marker_present = marker in sem_log
            jenkins_stage_status = sem_stages.get(stage_name)
            if jenkins_stage_status is None:
                inconclusive.append(f"{cid}: missing wfapi stage status for {stage_name!r}")
                print(
                    f"  - {cid}: INCONCLUSIVE (missing wfapi stage status for {stage_name!r})"
                )
                continue
            jenkins_executed = jenkins_marker_present and jenkins_stage_status == "SUCCESS"
            if not expected_exec:
                jenkins_skipped = (not jenkins_marker_present) and (
                    jenkins_stage_status in ("NOT_EXECUTED", "SKIPPED")
                )
            else:
                jenkins_skipped = False
            pb_decision = _eval_with_pipebridge_script(
                venv_py, eval_script, ast_obj, env_snap, tmp_root, idx
            )
            matched = (jenkins_executed == expected_exec) and (pb_decision == expected_exec)
            if not expected_exec:
                matched = matched and jenkins_skipped
            print(
                f"  - {cid}: expected={expected_exec} jenkins_stage={jenkins_stage_status} "
                f"marker={jenkins_marker_present} pipebridge={pb_decision} match={matched}"
            )
            if not matched:
                mismatches.append(cid)

        if inconclusive:
            raise RuntimeError(
                "INCONCLUSIVE differential evidence: " + "; ".join(inconclusive)
            )

        print("==> Parallel, sequential isolation, one-time mutation, and matrix inner-stage checks:")
        after_mut_status = sem_stages.get("AfterMutationSeesNewValue")
        print(f"  - AfterSkippedStage ran: {'MARKER_AFTER_SKIPPED_STAGE' in sem_log}")
        print(f"  - OneTimeMutation step 2 ran: {'MARKER_ONETIME_STEP2_RAN' in sem_log}")
        print(f"  - AfterMutationSeesNewValue skipped: {'MARKER_AFTER_MUTATION_OLD' not in sem_log} (status={after_mut_status})")
        print(f"  - BranchSkipped skipped: {'MARKER_BRANCH_SKIPPED' not in pm_log}")
        print(f"  - BranchActive ran: {'MARKER_BRANCH_ACTIVE' in pm_log}")
        print(f"  - AfterFanout ran: {'MARKER_AFTER_FANOUT' in pm_log}")
        for coord in ("linux", "mac", "true", "null"):
            onlylinux_present = f"MARKER_MATRIX_ONLYLINUX_{coord}" in pm_log
            always_present = f"MARKER_MATRIX_ALWAYS_{coord}" in pm_log
            print(f"  - Matrix[{coord}]: OnlyLinux={onlylinux_present} AlwaysInner={always_present}")

        assert "MARKER_AFTER_SKIPPED_STAGE" in sem_log, "AfterSkippedStage did not run"
        assert "MARKER_ONETIME_STEP2_RAN" in sem_log, "OneTimeMutation step 2 did not run"
        assert after_mut_status in ("NOT_EXECUTED", "SKIPPED"), (
            f"INCONCLUSIVE: missing/unexpected AfterMutationSeesNewValue wfapi status={after_mut_status!r}"
        )
        assert "MARKER_AFTER_MUTATION_OLD" not in sem_log, "AfterMutationSeesNewValue should be skipped"
        assert "MARKER_BRANCH_SKIPPED" not in pm_log, "BranchSkipped should be skipped"
        assert "MARKER_BRANCH_ACTIVE" in pm_log, "BranchActive did not run"
        assert "MARKER_AFTER_FANOUT" in pm_log, "AfterFanout did not run"
        for coord in ("linux", "mac", "true", "null"):
            assert f"MARKER_MATRIX_ALWAYS_{coord}" in pm_log, f"AlwaysInner missing for {coord}"
            onlylinux_present = f"MARKER_MATRIX_ONLYLINUX_{coord}" in pm_log
            assert onlylinux_present == (coord == "linux"), (
                f"OnlyLinux marker mismatch for {coord}: {onlylinux_present}"
            )

        if mismatches:
            print(
                f"DISCREPANCIES OBSERVED (Jenkins vs Pipebridge): {mismatches}",
                file=sys.stderr,
            )
            return 2
        return 0
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        cleanup_errors = cleanup()
        if cleanup_errors:
            for err in cleanup_errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"==> Verified disposable container {container_name} and temp dir {tmp_root} removed")


if __name__ == "__main__":
    raise SystemExit(main())
