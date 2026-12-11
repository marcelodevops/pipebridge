import hashlib
from pathlib import Path
import runpy
import stat
import subprocess
import zipfile

import pytest

probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/tools-gradle/install.py"))
ROOT = probe["ROOT"]


def archive(tmp_path, extra=None):
    path = tmp_path / "gradle.zip"
    with zipfile.ZipFile(path, "w") as z:
        entry = zipfile.ZipInfo(ROOT + "/bin/gradle")
        entry.external_attr = (stat.S_IFREG | 0o755) << 16
        z.writestr(entry, "#!/bin/sh\n")
        if extra:
            name, mode = extra
            entry = zipfile.ZipInfo(name)
            entry.external_attr = mode << 16
            z.writestr(entry, "unsafe")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_valid_archive(tmp_path):
    path, digest = archive(tmp_path)
    home = probe["extract_verified"](path, tmp_path / "home", digest)
    assert (home / "bin/gradle").is_file()


def test_bad_digest(tmp_path):
    path, _ = archive(tmp_path)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        probe["extract_verified"](path, tmp_path / "home", "0" * 64)
    assert not (tmp_path / "home").exists()


@pytest.mark.parametrize("name,mode", [
    ("../escape", stat.S_IFREG), ("/absolute", stat.S_IFREG),
    (ROOT + "/../escape", stat.S_IFREG), (ROOT + "/link", stat.S_IFLNK),
    (ROOT + "/back\\slash", stat.S_IFREG), ("other/file", stat.S_IFREG),
])
def test_unsafe_archive(tmp_path, name, mode):
    path, digest = archive(tmp_path, (name, mode))
    with pytest.raises(ValueError, match="Unsafe"):
        probe["extract_verified"](path, tmp_path / "home", digest)
    assert not (tmp_path / "home").exists()


def test_download_failure_does_not_publish(tmp_path):
    def run(command, **kwargs):
        assert command[-1] == probe["URL"]
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        Path(command[-2]).write_bytes(b"partial")
        raise subprocess.CalledProcessError(7, command)
    dest = tmp_path / "download"
    with pytest.raises(subprocess.CalledProcessError):
        probe["download_archive"](dest, run=run)
    assert not dest.exists()
    assert not list(tmp_path.iterdir())


def test_verifier_environment_is_minimal(tmp_path, monkeypatch):
    monkeypatch.setenv("JAVA_HOME", "/selected/jdk")
    monkeypatch.setenv("GRADLE_OPTS", "synthetic")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    env = probe["verifier_environment"](tmp_path / "gradle")
    assert set(env) == {"PATH", "JAVA_HOME", "GRADLE_HOME", "GRADLE_USER_HOME", "HOME", "LC_ALL"}
    assert env["JAVA_HOME"] == "/selected/jdk"
