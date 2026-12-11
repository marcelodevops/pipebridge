import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
import subprocess

import pytest

spec = importlib.util.spec_from_file_location("maven_probe", Path(__file__).parents[1] / "experiments/tools-maven/install.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def archive(tmp_path, entries):
    path = tmp_path / "maven.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, kind in entries:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            entry.mode = 0o755
            data = b"#!/bin/sh\n"
            if kind == tarfile.REGTYPE:
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
            else:
                entry.linkname = "/tmp"
                tar.addfile(entry)
    return path, hashlib.sha512(path.read_bytes()).hexdigest()


def test_verified_archive(tmp_path):
    path, digest = archive(tmp_path, [(probe.ROOT + "/bin/mvn", tarfile.REGTYPE)])
    dest = tmp_path / "installed"
    assert probe.extract_verified(path, dest, digest) == dest
    assert (dest / "bin/mvn").is_file()


def test_bad_digest(tmp_path):
    path, _ = archive(tmp_path, [(probe.ROOT + "/bin/mvn", tarfile.REGTYPE)])
    dest = tmp_path / "installed"
    with pytest.raises(ValueError, match="SHA-512 mismatch"):
        probe.extract_verified(path, dest, "0" * 128)
    assert not dest.exists()


@pytest.mark.parametrize("name,kind", [
    ("../escape", tarfile.REGTYPE),
    ("/absolute", tarfile.REGTYPE),
    (probe.ROOT + "/../escape", tarfile.REGTYPE),
    (probe.ROOT + "/link", tarfile.SYMTYPE),
    (probe.ROOT + "/link", tarfile.LNKTYPE),
    ("wrong-root/bin/mvn", tarfile.REGTYPE),
])
def test_unsafe_archive(tmp_path, name, kind):
    path, digest = archive(tmp_path, [(probe.ROOT + "/bin/mvn", tarfile.REGTYPE), (name, kind)])
    dest = tmp_path / "installed"
    with pytest.raises(ValueError, match="Unsafe"):
        probe.extract_verified(path, dest, digest)
    assert not dest.exists()


def test_existing_destination(tmp_path):
    path, digest = archive(tmp_path, [(probe.ROOT + "/bin/mvn", tarfile.REGTYPE)])
    dest = tmp_path / "installed"
    dest.mkdir()
    with pytest.raises(ValueError, match="already exists"):
        probe.extract_verified(path, dest, digest)


@pytest.mark.parametrize("kind", ["good", "path", "home", "version", "reported-home"])
def test_runtime_verification(tmp_path, monkeypatch, kind):
    home = tmp_path / "maven"
    binary = home / "bin/mvn"
    binary.parent.mkdir(parents=True)
    version = "3.9.10" if kind == "version" else probe.VERSION
    reported = tmp_path if kind == "reported-home" else home
    binary.write_text(f"#!/bin/sh\nprintf '%s\\n' 'Apache Maven {version}' 'Maven home: {reported}'\n")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent) if kind != "path" else str(tmp_path))
    monkeypatch.setenv("MAVEN_HOME", str(home) if kind != "home" else str(tmp_path))
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jdk"))
    if kind == "good":
        probe.verify(home)
    else:
        with pytest.raises(ValueError, match="mismatch"):
            probe.verify(home)


def test_repeat_directory_is_idempotent(tmp_path):
    directory = probe.ROOT + "/lib/jansi-native"
    path, digest = archive(tmp_path, [(directory, tarfile.DIRTYPE),
                                      (directory, tarfile.DIRTYPE),
                                      (probe.ROOT + "/bin/mvn", tarfile.REGTYPE)])
    assert probe.extract_verified(path, tmp_path / "installed", digest).is_dir()


def test_duplicate_file_rejected(tmp_path):
    member = (probe.ROOT + "/bin/mvn", tarfile.REGTYPE)
    path, digest = archive(tmp_path, [member, member])
    with pytest.raises(ValueError, match="Unsafe duplicate"):
        probe.extract_verified(path, tmp_path / "installed", digest)


def test_download_uses_fixed_url_and_minimal_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "https://invalid.example")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    dest = tmp_path / "archive"
    def run(command, **kwargs):
        assert command[0:2] == ["/usr/bin/curl", "--disable"]
        assert command[-1] == probe.URL
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        assert kwargs["check"] is True
        Path(command[-2]).write_bytes(b"downloaded")
    probe.download_archive(dest, run=run)
    assert dest.read_bytes() == b"downloaded"


def test_failed_download_never_publishes_partial_archive(tmp_path):
    dest = tmp_path / "archive"
    def run(command, **kwargs):
        Path(command[-2]).write_bytes(b"partial")
        raise subprocess.CalledProcessError(7, command)
    with pytest.raises(subprocess.CalledProcessError):
        probe.download_archive(dest, run=run)
    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []


def test_verification_environment_excludes_hooks_and_credentials(tmp_path, monkeypatch):
    for name in ["GITHUB_TOKEN", "MAVEN_OPTS", "MAVEN_ARGS", "JAVA_TOOL_OPTIONS", "BASH_ENV", "HTTPS_PROXY", "M2_HOME"]:
        monkeypatch.setenv(name, "synthetic")
    monkeypatch.setenv("JAVA_HOME", "/exact/jdk")
    env = probe.verifier_environment(tmp_path / "maven")
    assert set(env) == {"PATH", "JAVA_HOME", "MAVEN_HOME", "MAVEN_SKIP_RC", "HOME", "LC_ALL"}
    assert env["JAVA_HOME"] == "/exact/jdk"
    assert env["MAVEN_SKIP_RC"] == "1"
