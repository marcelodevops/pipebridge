"""Exercise the actual CLI-emitted build-tool scripts, not experimental copies."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import stat
import subprocess
import tarfile
import zipfile
from itertools import product

import pytest
import yaml

from pipebridge.cli import main

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(params=["maven", "gradle"])
def generated(request, tmp_path, monkeypatch):
    tool = request.param
    example = Path("examples") / f"tools-{tool}-opt-in"
    source = ROOT / example
    monkeypatch.chdir(tmp_path)
    example.mkdir(parents=True)
    for name in ("Jenkinsfile", "tools.json"):
        (example / name).write_bytes((source / name).read_bytes())
    # Keep generated script paths relative to the workspace.
    assert main(["convert", str(example / "Jenkinsfile"), "--tool-map",
                 str(example / "tools.json"), "--enable-tools",
                 f"--enable-{tool}-tools", "--output", str(example / "migration")]) == 0
    out = example / "migration"
    committed = source / "migration"
    assert (out / "workflow.yml").read_bytes() == (committed / "workflow.yml").read_bytes()
    assert {p.name for p in (out / "scripts").iterdir()} == {
        p.name for p in (committed / "scripts").iterdir()}
    for path in (out / "scripts").iterdir():
        assert path.read_bytes() == (committed / "scripts" / path.name).read_bytes()
    report = json.loads((out / "migration-report.json").read_text())
    assert report["tools"][f"{tool}_adapter"]["runtime_verification"] == "not_performed"
    return tool, runpy.run_path(str(out / "scripts" / f"pipebridge_{tool}.py"))


def make_archive(tool, runtime, path, case):
    launcher = runtime["ROOT"] + "/bin/" + ("mvn" if tool == "maven" else "gradle")
    extra = {"traversal": runtime["ROOT"] + "/../escape",
             "absolute": "/escape", "link": runtime["ROOT"] + "/link",
             "duplicate": launcher, "wrong-root": "other/file"}
    entries = [launcher] if case != "missing" else []
    if case in extra:
        entries.append(extra[case])
    if tool == "maven":
        with tarfile.open(path, "w:gz") as archive:
            for name in entries:
                entry = tarfile.TarInfo(name)
                entry.mode = 0o755
                if case == "link" and name == extra["link"]:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "/tmp"
                    archive.addfile(entry)
                else:
                    data = b"#!/bin/sh\n"
                    entry.size = len(data)
                    archive.addfile(entry, io.BytesIO(data))
        return hashlib.sha512(path.read_bytes()).hexdigest()
    with zipfile.ZipFile(path, "w") as archive:
        for name in entries:
            entry = zipfile.ZipInfo(name)
            mode = stat.S_IFLNK if case == "link" and name == extra["link"] else stat.S_IFREG
            entry.external_attr = (mode | 0o755) << 16
            if case == "duplicate" and name in archive.namelist():
                with pytest.warns(UserWarning, match="Duplicate name"):
                    archive.writestr(entry, "#!/bin/sh\n")
            else:
                archive.writestr(entry, "#!/bin/sh\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("case", ["good", "digest", "traversal", "absolute",
                                  "link", "duplicate", "wrong-root", "missing"])
def test_emitted_archive_validation(generated, tmp_path, case):
    tool, runtime = generated
    archive = tmp_path / "archive"
    digest = make_archive(tool, runtime, archive, case)
    destination = tmp_path / "installed"
    if case == "good":
        assert runtime["extract_verified"](archive, destination, digest) == destination
        assert (destination / "bin" / ("mvn" if tool == "maven" else "gradle")).is_file()
    else:
        with pytest.raises(ValueError):
            runtime["extract_verified"](archive, destination,
                                        "0" * len(digest) if case == "digest" else digest)
        assert not destination.exists()
        assert not (tmp_path / "escape").exists()


def test_emitted_download_isolated_and_partial_failure(generated, tmp_path, monkeypatch):
    _, runtime = generated
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    monkeypatch.setenv("HTTPS_PROXY", "synthetic")
    destination = tmp_path / "download"
    before = set(tmp_path.iterdir())

    def fail(command, **kwargs):
        assert command[-1] == runtime["URL"]
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        assert "--disable" in command and "--noproxy" in command
        Path(command[-2]).write_bytes(b"partial")
        raise subprocess.CalledProcessError(7, command)

    with pytest.raises(subprocess.CalledProcessError):
        runtime["download_archive"](destination, run=fail)
    assert set(tmp_path.iterdir()) == before


@pytest.mark.parametrize("case", ["good", "path", "home", "version"])
def test_emitted_executable_verification(generated, tmp_path, monkeypatch, case):
    tool, runtime = generated
    home = tmp_path.resolve() / "selected"
    binary = home / "bin" / ("mvn" if tool == "maven" else "gradle")
    binary.parent.mkdir(parents=True)
    version = runtime["VERSION"] if case != "version" else "0.0.0"
    output = f"Apache Maven {version}\\nMaven home: {home}" if tool == "maven" else f"Gradle {version}"
    binary.write_text(f"#!/bin/sh\nprintf '%b\\n' '{output}'\n")
    binary.chmod(0o755)
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jdk"))
    monkeypatch.setenv("PATH", str(binary.parent if case != "path" else tmp_path))
    monkeypatch.setenv(f"{tool.upper()}_HOME", str(home if case != "home" else tmp_path))
    if tool == "gradle":
        private = home.parent / "user-home"
        private.mkdir()
        monkeypatch.setenv("GRADLE_USER_HOME", str(private))
    if case == "good":
        runtime["verify"](home)
    else:
        with pytest.raises(ValueError, match="mismatch"):
            runtime["verify"](home)


@pytest.mark.parametrize("tool", ["maven", "gradle"])
@pytest.mark.parametrize("enable, maven, gradle", list(product([False, True], repeat=3)))
def test_build_tool_opt_in_matrix(tool, enable, maven, gradle):
    from pipebridge.analysis import analyze_source
    from pipebridge.toolmap import load_tool_map
    from pipebridge.workflow import generate_workflow

    example = ROOT / "examples" / f"tools-{tool}-opt-in"
    analysis = analyze_source((example / "Jenkinsfile").read_text(),
                              tool_map=load_tool_map(example / "tools.json"),
                              enable_tools=enable, enable_maven_tools=maven,
                              enable_gradle_tools=gradle)
    expected = enable and (maven if tool == "maven" else gradle)
    assert analysis.tools_enabled == expected
    assert analysis.conversion_blocked != expected
    if not expected:
        assert all(job["if"] is False for job in
                   yaml.safe_load(generate_workflow(analysis))["jobs"].values())
