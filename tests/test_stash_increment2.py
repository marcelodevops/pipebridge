"""Tests for Increment 2: cross-job stash/unstash through validated artifact archives."""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.stash import (
    STASH_HELPER_SOURCE,
    UNSTASH_HELPER_SOURCE,
    assign_artifact_names,
)
from pipebridge.workflow import (
    DOWNLOAD_ARTIFACT_REPO,
    DOWNLOAD_ARTIFACT_SHA,
    UPLOAD_ARTIFACT_REPO,
    UPLOAD_ARTIFACT_SHA,
    generate_workflow,
)
from pipebridge.workspace import load_workspace_contract

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples" / "parallel-matrix"


def _write_contract(
    path: Path,
    jobs: dict[str, dict[str, list[str]]] | list[str],
    *,
    ack: bool = True,
) -> Path:
    if isinstance(jobs, list):
        jobs_obj = {
            jid: {"produces_stashes": [], "consumes_stashes": []}
            for jid in jobs
        }
    else:
        jobs_obj = jobs
    payload = {
        "schema_version": 1,
        "isolated_jobs_acknowledged": ack,
        "jobs": jobs_obj,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _resolve_expr(val: str, *, job_rt: Path, job_id: str, run_id: str = "2002", attempt: str = "1") -> str:
    return (
        val.replace("${{ runner.temp }}", str(job_rt))
        .replace("${{ github.run_id }}", run_id)
        .replace("${{ github.run_attempt }}", attempt)
        .replace("${{ github.job }}", job_id)
    )


def _execute_workflow_dag_with_artifacts(
    workflow_yaml: str,
    base_dir: Path,
    *,
    shared_runner_temp: Path | None = None,
    run_id: str = "2002",
    attempt: str = "1",
    extra_env: dict[str, str] | None = None,
) -> tuple[dict[str, dict], dict[str, bytes]]:
    """Execute a generated multi-job workflow in topological needs order.

    Each job receives its own isolated workspace copied from ``base_dir``
    (modeling ``actions/checkout``). The ONLY data transferred between jobs
    is the opaque archive bytes captured by ``actions/upload-artifact`` and
    written into the consumer's ``actions/download-artifact`` path.
    """
    parsed = yaml.safe_load(workflow_yaml)
    jobs_spec = parsed["jobs"]
    results: dict[str, dict] = {}
    artifact_store: dict[str, bytes] = {}
    pending = list(jobs_spec.keys())

    while pending:
        progressed = False
        for job_id in list(pending):
            spec = jobs_spec[job_id]
            raw_needs = spec.get("needs", [])
            needs = [raw_needs] if isinstance(raw_needs, str) else list(raw_needs)
            if not all(n in results for n in needs):
                continue
            pending.remove(job_id)
            progressed = True

            if spec.get("if") is False:
                results[job_id] = {"status": "disabled", "stdout": "", "stderr": "", "returncode": None}
                continue

            if any(results[n]["status"] != "success" for n in needs):
                results[job_id] = {"status": "skipped", "stdout": "", "stderr": "", "returncode": None}
                continue

            job_ws = base_dir.parent / f"ws_{job_id}"
            if job_ws.exists():
                shutil.rmtree(job_ws)
            shutil.copytree(base_dir, job_ws)

            job_rt = shared_runner_temp if shared_runner_temp is not None else (base_dir.parent / f"rt_{job_id}")
            job_rt.mkdir(parents=True, exist_ok=True)

            job_env = os.environ.copy()
            job_env["GITHUB_WORKSPACE"] = str(job_ws)
            job_env["RUNNER_TEMP"] = str(job_rt)
            if extra_env:
                job_env.update(extra_env)
            for k, v in (spec.get("env") or {}).items():
                job_env[k] = str(v)

            job_failed = False
            out_chunks: list[str] = []
            err_chunks: list[str] = []
            last_rc = 0

            for step in spec.get("steps", []):
                step_if = step.get("if")
                if job_failed and step_if != "always()":
                    continue

                uses = step.get("uses", "")
                if uses:
                    if uses.startswith(f"{UPLOAD_ARTIFACT_REPO}@"):
                        assert uses == f"{UPLOAD_ARTIFACT_REPO}@{UPLOAD_ARTIFACT_SHA}"
                        with_args = step["with"]
                        art_name = str(with_args["name"])
                        art_path = Path(
                            _resolve_expr(
                                str(with_args["path"]),
                                job_rt=job_rt,
                                job_id=job_id,
                                run_id=run_id,
                                attempt=attempt,
                            )
                        )
                        assert with_args.get("retention-days") == 1
                        assert with_args.get("if-no-files-found") == "error"
                        if not art_path.is_file():
                            job_failed = True
                            last_rc = 1
                            err_chunks.append(f"upload-artifact: file not found: {art_path}\n")
                        else:
                            artifact_store[art_name] = art_path.read_bytes()
                    elif uses.startswith(f"{DOWNLOAD_ARTIFACT_REPO}@"):
                        assert uses == f"{DOWNLOAD_ARTIFACT_REPO}@{DOWNLOAD_ARTIFACT_SHA}"
                        with_args = step["with"]
                        art_name = str(with_args["name"])
                        dl_dir = Path(
                            _resolve_expr(
                                str(with_args["path"]),
                                job_rt=job_rt,
                                job_id=job_id,
                                run_id=run_id,
                                attempt=attempt,
                            )
                        )
                        if art_name not in artifact_store:
                            job_failed = True
                            last_rc = 1
                            err_chunks.append(f"download-artifact: artifact not found: {art_name}\n")
                        else:
                            dl_dir.mkdir(parents=True, exist_ok=True)
                            (dl_dir / "stash.tar.gz").write_bytes(artifact_store[art_name])
                    continue

                run_cmd = step.get("run", "")
                step_env = job_env.copy()
                for k, v in (step.get("env") or {}).items():
                    val = _resolve_expr(
                        str(v),
                        job_rt=job_rt,
                        job_id=job_id,
                        run_id=run_id,
                        attempt=attempt,
                    )
                    if val.startswith("${{ secrets.") and val.endswith(" }}"):
                        sec_name = val[len("${{ secrets.") : -len(" }}")].strip()
                        val = (extra_env or {}).get(sec_name, f"secret-val-{sec_name}")
                    step_env[k] = val

                proc = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run_cmd],
                    cwd=job_ws,
                    env=step_env,
                    capture_output=True,
                    text=True,
                )
                out_chunks.append(proc.stdout)
                err_chunks.append(proc.stderr)
                if proc.returncode != 0 and not step.get("continue-on-error"):
                    job_failed = True
                    last_rc = proc.returncode

            results[job_id] = {
                "status": "failure" if job_failed else "success",
                "stdout": "".join(out_chunks),
                "stderr": "".join(err_chunks),
                "returncode": last_rc,
                "workspace": job_ws,
                "runner_temp": job_rt,
            }
        assert progressed, f"Cycle or unresolved needs in workflow jobs: {pending}"

    return results, artifact_store


# ---- 1. Build -> Parallel Unit/Lint -> Package acceptance ---------------


def test_build_parallel_package_archive_transport_exec_mode_and_exclusions(tmp_path):
    jf = EXAMPLES_DIR / "success" / "build-parallel-package.Jenkinsfile"
    contract = EXAMPLES_DIR / "success" / "build-parallel-package.workspace-contract.json"

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    out_rel = Path("migration")

    old_cwd = os.getcwd()
    try:
        os.chdir(repo_dir)
        rc = main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(contract),
                "--output",
                str(out_rel),
            ]
        )
    finally:
        os.chdir(old_cwd)

    assert rc == 0
    wf_path = repo_dir / out_rel / "workflow.yml"
    wf_text = wf_path.read_text(encoding="utf-8")
    report = json.loads((repo_dir / out_rel / "migration-report.json").read_text(encoding="utf-8"))

    assert report["exit_code"] == 0
    assert report["blockers"] == []
    assert "PB-ASSUME-WORKSPACE-ISOLATION" in report["assumptions"]
    assert "PB-ASSUME-ARTIFACT-STASH" in report["assumptions"]
    assert "PB-SINGLE-JOB" not in report["assumptions"]

    parsed_wf = yaml.safe_load(wf_text)
    jobs = parsed_wf["jobs"]
    assert list(jobs.keys()) == ["build", "verify-unit-tests", "verify-lint", "package"]
    assert all("if" not in job for job in jobs.values())

    # Execute DAG across isolated workspaces, transferring ONLY the tar.gz artifact blob
    exec_results, artifacts = _execute_workflow_dag_with_artifacts(wf_text, repo_dir)
    assert "pb-stash-dist-bin-ad227f20cf42" in artifacts
    assert exec_results["build"]["status"] == "success"
    assert exec_results["verify-unit-tests"]["status"] == "success"
    assert "unit tests succeeded" in exec_results["verify-unit-tests"]["stdout"]
    assert exec_results["verify-lint"]["status"] == "success"
    assert "lint checks succeeded" in exec_results["verify-lint"]["stdout"]
    assert exec_results["package"]["status"] == "success"

    # Verify restored dist/app.bin path, bytes, and executable mode in both consumer workspaces
    for consumer_id in ("verify-unit-tests", "package"):
        restored_bin = exec_results[consumer_id]["workspace"] / "dist" / "app.bin"
        assert restored_bin.is_file()
        assert os.access(restored_bin, os.X_OK)
        assert (restored_bin.stat().st_mode & 0o777) == 0o755
        assert restored_bin.read_text(encoding="utf-8") == "#!/usr/bin/env bash\nprintf binary-payload\n"

    assert (exec_results["package"]["workspace"] / "dist" / "app.tar.gz").is_file()


# ---- 2. Hidden files, exclusions, and mode sanitization -----------------


def test_archive_hidden_files_exclusions_and_setuid_stripping(tmp_path):
    stash_py = tmp_path / "pipebridge_stash.py"
    unstash_py = tmp_path / "pipebridge_unstash.py"
    stash_py.write_text(STASH_HELPER_SOURCE, encoding="utf-8")
    unstash_py.write_text(UNSTASH_HELPER_SOURCE, encoding="utf-8")

    ws_prod = tmp_path / "ws_prod"
    ws_cons = tmp_path / "ws_cons"
    rt = tmp_path / "rt"
    (ws_prod / "dist" / ".hidden").mkdir(parents=True)
    ws_cons.mkdir()
    rt.mkdir()

    bin_file = ws_prod / "dist" / "tool.sh"
    bin_file.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    # Set 0o4755 (setuid + rwxr-xr-x) if supported by OS
    try:
        os.chmod(bin_file, 0o4755)
    except OSError:
        os.chmod(bin_file, 0o0755)

    hidden_file = ws_prod / "dist" / ".hidden" / ".env.config"
    hidden_file.write_text("SECRET_CFG=1\n", encoding="utf-8")
    excluded_tmp = ws_prod / "dist" / "scratch.tmp"
    excluded_tmp.write_text("discard-me\n", encoding="utf-8")

    prod_root = rt / "pipebridge-1-1-prod"
    cons_root = rt / "pipebridge-1-1-cons"

    p_res = subprocess.run(
        [sys.executable, str(stash_py), "--archive", "bundle", "dist/**", "dist/*.tmp"],
        env={
            "GITHUB_WORKSPACE": str(ws_prod),
            "RUNNER_TEMP": str(rt),
            "PIPEBRIDGE_STASH_ROOT": str(prod_root),
        },
        capture_output=True,
        text=True,
    )
    assert p_res.returncode == 0, p_res.stderr
    archive_file = prod_root / "stash-archive" / "bundle" / "stash.tar.gz"
    assert archive_file.is_file()

    # Check tar header mode has 0o7000 bits stripped
    with tarfile.open(archive_file, "r:gz") as tf:
        names = {m.name: m for m in tf.getmembers()}
        assert set(names.keys()) == {"dist/.hidden/.env.config", "dist/tool.sh"}
        assert (names["dist/tool.sh"].mode & 0o7000) == 0
        assert (names["dist/tool.sh"].mode & 0o0777) == 0o0755

    # Transfer archive to consumer staging
    cons_archive_dir = cons_root / "unstash-archive" / "bundle"
    cons_archive_dir.mkdir(parents=True)
    shutil.copy2(archive_file, cons_archive_dir / "stash.tar.gz")

    u_res = subprocess.run(
        [sys.executable, str(unstash_py), "--archive", "bundle"],
        env={
            "GITHUB_WORKSPACE": str(ws_cons),
            "RUNNER_TEMP": str(rt),
            "PIPEBRIDGE_STASH_ROOT": str(cons_root),
        },
        capture_output=True,
        text=True,
    )
    assert u_res.returncode == 0, u_res.stderr
    assert (ws_cons / "dist" / "tool.sh").is_file()
    assert (ws_cons / "dist" / "tool.sh").stat().st_mode & 0o0777 == 0o0755
    assert (ws_cons / "dist" / ".hidden" / ".env.config").read_text(encoding="utf-8") == "SECRET_CFG=1\n"
    assert not (ws_cons / "dist" / "scratch.tmp").exists()
    # Unstash cleans up its staging directory after restoration
    assert not cons_archive_dir.exists()


# ---- 3. Mixed local and cross-job consumption ---------------------------


def test_mixed_local_and_cross_job_stash_consumption(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && printf "shared-payload" > dist/data.txt'
                stash name: 'shared-stash', includes: 'dist/**'
                sh 'rm -rf dist'
                unstash 'shared-stash'
                sh 'printf "local:%s\\n" "$(cat dist/data.txt)"'
            }
        }
        stage('Verify') {
            parallel {
                stage('Consumer A') {
                    steps {
                        unstash 'shared-stash'
                        sh 'printf "cons-a:%s\\n" "$(cat dist/data.txt)"'
                    }
                }
                stage('Consumer B') {
                    steps {
                        unstash 'shared-stash'
                        sh 'printf "cons-b:%s\\n" "$(cat dist/data.txt)"'
                    }
                }
            }
        }
    }
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")
    contract_path = _write_contract(
        tmp_path / "contract.json",
        {
            "build": {"produces_stashes": ["shared-stash"], "consumes_stashes": []},
            "verify-consumer-a": {"produces_stashes": [], "consumes_stashes": ["shared-stash"]},
            "verify-consumer-b": {"produces_stashes": [], "consumes_stashes": ["shared-stash"]},
        },
    )

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    old_cwd = os.getcwd()
    try:
        os.chdir(repo_dir)
        rc = main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(contract_path),
                "--output",
                "migration",
            ]
        )
    finally:
        os.chdir(old_cwd)

    assert rc == 0
    wf_text = (repo_dir / "migration" / "workflow.yml").read_text(encoding="utf-8")
    assert "--archive-and-local" in wf_text

    exec_results, _ = _execute_workflow_dag_with_artifacts(wf_text, repo_dir)
    assert exec_results["build"]["status"] == "success"
    assert exec_results["build"]["stdout"].strip() == "local:shared-payload"
    assert exec_results["verify-consumer-a"]["status"] == "success"
    assert exec_results["verify-consumer-a"]["stdout"].strip() == "cons-a:shared-payload"
    assert exec_results["verify-consumer-b"]["status"] == "success"
    assert exec_results["verify-consumer-b"]["stdout"].strip() == "cons-b:shared-payload"


# ---- 4. Non-upstream (sibling) producer and valid contract cannot bypass -


def test_sibling_parallel_branch_stash_is_not_dominating_and_contract_cannot_bypass(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Parallel Branches') {
            parallel {
                stage('Producer Branch') {
                    steps {
                        sh 'mkdir -p out && echo hi > out/a.txt'
                        stash name: 'sib-stash', includes: 'out/**'
                    }
                }
                stage('Consumer Branch') {
                    steps {
                        unstash 'sib-stash'
                        sh 'cat out/a.txt'
                    }
                }
            }
        }
    }
}
"""
    contract = load_workspace_contract(
        _write_contract(
            tmp_path / "contract.json",
            {
                "parallel-branches-producer-branch": {"produces_stashes": [], "consumes_stashes": []},
                "parallel-branches-consumer-branch": {"produces_stashes": [], "consumes_stashes": []},
            },
        )
    )
    res = analyze_source(source, workspace_contract=contract)
    assert res.conversion_blocked
    assert "PB-STASH-MISSING" in [f.code for f in res.findings if f.is_blocker]
    wf = yaml.safe_load(generate_workflow(res))
    assert all(job.get("if") is False for job in wf["jobs"].values())


# ---- 5. Malicious archive members rejected in Phase 1 before any write --


def _build_custom_tar_gz(path: Path, build_fn) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as tf:
        build_fn(tf)


def _add_reg_member(tf: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name=name)
    info.type = tarfile.REGTYPE
    info.size = len(data)
    info.mode = mode
    tf.addfile(info, io.BytesIO(data))


@pytest.mark.parametrize(
    "case_name",
    [
        "dotdot_traversal",
        "leading_slash",
        "trailing_slash",
        "backslash_path",
        "symlink_member",
        "hardlink_member",
        "fifo_member",
        "dir_member",
        "duplicate_member",
        "file_dir_collision",
        "dest_parent_symlink",
        "dest_leaf_symlink",
        "dest_leaf_is_dir",
        "dest_parent_is_file",
    ],
)
def test_malicious_archive_members_fail_prevalidation_with_zero_workspace_writes(tmp_path, case_name):
    unstash_py = tmp_path / "pipebridge_unstash.py"
    unstash_py.write_text(UNSTASH_HELPER_SOURCE, encoding="utf-8")

    ws = tmp_path / "ws"
    rt = tmp_path / "rt"
    outside = tmp_path / "outside"
    ws.mkdir()
    rt.mkdir()
    outside.mkdir()
    outside_sentinel = outside / "sentinel.txt"
    outside_sentinel.write_text("OUTSIDE_UNTOUCHED", encoding="utf-8")
    existing_sibling = ws / "aaa_first.txt"
    existing_sibling.write_text("ORIGINAL_SIBLING", encoding="utf-8")

    scoped_root = rt / "pipebridge-1-1-test"
    archive_path = scoped_root / "unstash-archive" / "mal" / "stash.tar.gz"

    if case_name == "dotdot_traversal":
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "../outside/sentinel.txt", b"PWNED"),
            ),
        )
    elif case_name == "leading_slash":
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "/etc/passwd", b"PWNED"),
            ),
        )
    elif case_name == "trailing_slash":
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "dir/", b"PWNED"),
            ),
        )
    elif case_name == "backslash_path":
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "dir\\evil.txt", b"PWNED"),
            ),
        )
    elif case_name == "symlink_member":
        def _build_sym(tf):
            _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN")
            info = tarfile.TarInfo(name="sym.txt")
            info.type = tarfile.SYMTYPE
            info.linkname = str(outside_sentinel)
            tf.addfile(info)
        _build_custom_tar_gz(archive_path, _build_sym)
    elif case_name == "hardlink_member":
        def _build_lnk(tf):
            _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN")
            info = tarfile.TarInfo(name="hard.txt")
            info.type = tarfile.LNKTYPE
            info.linkname = "aaa_first.txt"
            tf.addfile(info)
        _build_custom_tar_gz(archive_path, _build_lnk)
    elif case_name == "fifo_member":
        def _build_fifo(tf):
            _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN")
            info = tarfile.TarInfo(name="pipe.fifo")
            info.type = tarfile.FIFOTYPE
            tf.addfile(info)
        _build_custom_tar_gz(archive_path, _build_fifo)
    elif case_name == "dir_member":
        def _build_dir(tf):
            _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN")
            info = tarfile.TarInfo(name="subdir")
            info.type = tarfile.DIRTYPE
            tf.addfile(info)
        _build_custom_tar_gz(archive_path, _build_dir)
    elif case_name == "duplicate_member":
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"FIRST"),
                _add_reg_member(tf, "aaa_first.txt", b"SECOND"),
            ),
        )
    elif case_name == "file_dir_collision":
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "conflict", b"AS_FILE"),
                _add_reg_member(tf, "conflict/child.txt", b"AS_DIR_CHILD"),
            ),
        )
    elif case_name == "dest_parent_symlink":
        (ws / "link_parent").symlink_to(outside)
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "link_parent/sentinel.txt", b"PWNED"),
            ),
        )
    elif case_name == "dest_leaf_symlink":
        (ws / "leaf_link.txt").symlink_to(outside_sentinel)
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "leaf_link.txt", b"PWNED"),
            ),
        )
    elif case_name == "dest_leaf_is_dir":
        (ws / "existing_dir").mkdir()
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "existing_dir", b"FILE_OVER_DIR"),
            ),
        )
    elif case_name == "dest_parent_is_file":
        (ws / "existing_file").write_text("KEEP_FILE", encoding="utf-8")
        _build_custom_tar_gz(
            archive_path,
            lambda tf: (
                _add_reg_member(tf, "aaa_first.txt", b"OVERWRITTEN"),
                _add_reg_member(tf, "existing_file/child.txt", b"CHILD_UNDER_FILE"),
            ),
        )

    proc = subprocess.run(
        [sys.executable, str(unstash_py), "--archive", "mal"],
        env={
            "GITHUB_WORKSPACE": str(ws),
            "RUNNER_TEMP": str(rt),
            "PIPEBRIDGE_STASH_ROOT": str(scoped_root),
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert existing_sibling.read_text(encoding="utf-8") == "ORIGINAL_SIBLING"
    assert outside_sentinel.read_text(encoding="utf-8") == "OUTSIDE_UNTOUCHED"
    assert list(ws.rglob(".pipebridge-unstash-*.tmp")) == []
    assert not archive_path.parent.exists()


# ---- 6. Corrupt / truncated archives & mid-restoration fault injection --


def test_corrupt_and_truncated_archives_fail_cleanly_without_temp_files(tmp_path):
    unstash_py = tmp_path / "pipebridge_unstash.py"
    unstash_py.write_text(UNSTASH_HELPER_SOURCE, encoding="utf-8")

    ws = tmp_path / "ws"
    rt = tmp_path / "rt"
    ws.mkdir()
    rt.mkdir()
    (ws / "existing.txt").write_text("KEEP_ME", encoding="utf-8")

    scoped_root = rt / "pipebridge-1-1-corrupt"

    # Case A: Not a valid gzip file at all -> Phase 1 failure (exit 2)
    arch_a = scoped_root / "unstash-archive" / "corrupt-a" / "stash.tar.gz"
    arch_a.parent.mkdir(parents=True, exist_ok=True)
    arch_a.write_bytes(b"not-a-gzip-archive-at-all")

    proc_a = subprocess.run(
        [sys.executable, str(unstash_py), "--archive", "corrupt-a"],
        env={
            "GITHUB_WORKSPACE": str(ws),
            "RUNNER_TEMP": str(rt),
            "PIPEBRIDGE_STASH_ROOT": str(scoped_root),
        },
        capture_output=True,
        text=True,
    )
    assert proc_a.returncode == 2
    assert "corrupt or unreadable stash archive" in proc_a.stderr
    assert not arch_a.parent.exists()
    assert list(ws.rglob(".pipebridge-unstash-*.tmp")) == []

    # Case B: Truncated tar.gz archive -> fails cleanly without leftover temp files
    valid_tar_gz = tmp_path / "valid.tar.gz"
    _build_custom_tar_gz(
        valid_tar_gz,
        lambda tf: (
            _add_reg_member(tf, "first.txt", b"A" * 4096),
            _add_reg_member(tf, "existing.txt", b"B" * 65536),
        ),
    )
    raw_bytes = valid_tar_gz.read_bytes()
    arch_b = scoped_root / "unstash-archive" / "corrupt-b" / "stash.tar.gz"
    arch_b.parent.mkdir(parents=True, exist_ok=True)
    arch_b.write_bytes(raw_bytes[: len(raw_bytes) // 2])

    proc_b = subprocess.run(
        [sys.executable, str(unstash_py), "--archive", "corrupt-b"],
        env={
            "GITHUB_WORKSPACE": str(ws),
            "RUNNER_TEMP": str(rt),
            "PIPEBRIDGE_STASH_ROOT": str(scoped_root),
        },
        capture_output=True,
        text=True,
    )
    assert proc_b.returncode in (1, 2)
    assert "pipebridge-unstash:" in proc_b.stderr
    assert (ws / "existing.txt").read_text(encoding="utf-8") == "KEEP_ME"
    assert not arch_b.parent.exists()
    assert list(ws.rglob(".pipebridge-unstash-*.tmp")) == []


def test_injected_mid_restoration_failure_preserves_failing_destination_and_keeps_earlier_committed_file(tmp_path):
    unstash_py = tmp_path / "pipebridge_unstash.py"
    unstash_py.write_text(UNSTASH_HELPER_SOURCE, encoding="utf-8")

    ws = tmp_path / "ws"
    rt = tmp_path / "rt"
    ws.mkdir()
    rt.mkdir()
    # Pre-populate file 2 in workspace to prove its original bytes stay intact when file 2 fails
    (ws / "b_second.txt").write_text("SECOND_ORIGINAL_BYTES", encoding="utf-8")

    scoped_root = rt / "pipebridge-1-1-midfail"
    arch_path = scoped_root / "unstash-archive" / "mid" / "stash.tar.gz"
    _build_custom_tar_gz(
        arch_path,
        lambda tf: (
            _add_reg_member(tf, "a_first.txt", b"FIRST_COMMITTED_BYTES"),
            _add_reg_member(tf, "b_second.txt", b"SECOND_NEW_BYTES"),
            _add_reg_member(tf, "c_third.txt", b"THIRD_NEW_BYTES"),
        ),
    )

    proc = subprocess.run(
        [sys.executable, str(unstash_py), "--archive", "mid"],
        env={
            "GITHUB_WORKSPACE": str(ws),
            "RUNNER_TEMP": str(rt),
            "PIPEBRIDGE_STASH_ROOT": str(scoped_root),
            "PIPEBRIDGE_TEST_FAULT_AFTER_FILES": "1",
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "pipebridge-unstash: failed restoring 'b_second.txt' from stash 'mid'" in proc.stderr
    # 1. Previously restored file 1 remains on disk
    assert (ws / "a_first.txt").read_text(encoding="utf-8") == "FIRST_COMMITTED_BYTES"
    # 2. Failing destination file 2 retains its exact original bytes (never half-written)
    assert (ws / "b_second.txt").read_text(encoding="utf-8") == "SECOND_ORIGINAL_BYTES"
    # 3. Subsequent file 3 was never created
    assert not (ws / "c_third.txt").exists()
    # 4. Zero temporary files and zero staging directories remain
    assert list(ws.rglob(".pipebridge-unstash-*.tmp")) == []
    assert not arch_path.parent.exists()


# ---- 7. Self-hosted runner stale storage isolation ----------------------


def test_stale_storage_from_another_run_or_job_is_never_consumed_or_deleted(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && printf "fresh-payload" > dist/msg.txt'
                stash name: 'app-msg', includes: 'dist/**'
            }
        }
        stage('Verify') {
            parallel {
                stage('Check') {
                    steps {
                        unstash 'app-msg'
                        sh 'cat dist/msg.txt'
                    }
                }
            }
        }
    }
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")
    contract_path = _write_contract(
        tmp_path / "contract.json",
        {
            "build": {"produces_stashes": ["app-msg"], "consumes_stashes": []},
            "verify-check": {"produces_stashes": [], "consumes_stashes": ["app-msg"]},
        },
    )
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    old_cwd = os.getcwd()
    try:
        os.chdir(repo_dir)
        rc = main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(contract_path),
                "--output",
                "migration",
            ]
        )
    finally:
        os.chdir(old_cwd)
    assert rc == 0
    wf_text = (repo_dir / "migration" / "workflow.yml").read_text(encoding="utf-8")

    # Simulate a shared persistent RUNNER_TEMP containing stale stashes from another run/job
    shared_rt = tmp_path / "shared_runner_temp"
    stale_other_run = shared_rt / "pipebridge-999-1-build" / "stash-archive" / "app-msg"
    stale_other_job = shared_rt / "pipebridge-2002-1-unrelated-job" / "unstash-archive" / "app-msg"
    _build_custom_tar_gz(
        stale_other_run / "stash.tar.gz",
        lambda tf: _add_reg_member(tf, "dist/msg.txt", b"STALE_WRONG_PAYLOAD"),
    )
    _build_custom_tar_gz(
        stale_other_job / "stash.tar.gz",
        lambda tf: _add_reg_member(tf, "dist/msg.txt", b"STALE_OTHER_JOB_PAYLOAD"),
    )

    exec_results, _ = _execute_workflow_dag_with_artifacts(
        wf_text,
        repo_dir,
        shared_runner_temp=shared_rt,
        run_id="2002",
        attempt="1",
    )
    assert exec_results["build"]["status"] == "success"
    assert exec_results["verify-check"]["status"] == "success"
    assert exec_results["verify-check"]["stdout"].strip() == "fresh-payload"

    # Both current jobs cleaned up their own scoped roots
    assert not (shared_rt / "pipebridge-2002-1-build").exists()
    assert not (shared_rt / "pipebridge-2002-1-verify-check").exists()
    # Stale directories belonging to other runs/jobs were neither consumed nor deleted
    assert (stale_other_run / "stash.tar.gz").is_file()
    assert (stale_other_job / "stash.tar.gz").is_file()


# ---- 8. Deterministic artifact-name collision extension & fallback ------


def test_assign_artifact_names_collision_extension_and_forced_full_collision_fallback():
    # 1. Punctuation difference ('app.bin' vs 'app_bin') produces distinct names at k=12
    natural = assign_artifact_names(["app.bin", "app_bin"])
    assert natural["app.bin"] != natural["app_bin"]
    assert natural["app.bin"].startswith("pb-stash-app_bin-")
    assert natural["app_bin"].startswith("pb-stash-app_bin-")

    # 2. Stub hash_fn where first 12 hex chars collide, but chars 13..16 differ -> extends to k=16
    shared_12 = "abcdef012345"
    digests_16 = {
        b"app.bin": shared_12 + "1111" + ("0" * 48),
        b"app_bin": shared_12 + "2222" + ("0" * 48),
    }
    extended = assign_artifact_names(["app.bin", "app_bin"], hash_fn=lambda b: digests_16[b])
    assert extended["app.bin"] == f"pb-stash-app_bin-{shared_12}1111"
    assert extended["app_bin"] == f"pb-stash-app_bin-{shared_12}2222"
    assert extended["app.bin"] != extended["app_bin"]

    # 3. Stub hash_fn where full 64-char digest is identical -> deterministic -2 ordinal fallback
    identical_64 = "f" * 64
    fallback = assign_artifact_names(["app.bin", "app_bin"], hash_fn=lambda _b: identical_64)
    assert fallback["app.bin"] == f"pb-stash-app_bin-{identical_64}"
    assert fallback["app_bin"] == f"pb-stash-app_bin-{identical_64}-2"
    assert len(fallback["app.bin"]) <= 128
    assert len(fallback["app_bin"]) <= 128
