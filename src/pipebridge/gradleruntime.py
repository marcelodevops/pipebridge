"""Standalone generated Gradle runtime; no conversion-time execution."""
import hashlib
import os
import platform
import sys
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

VERSION = "8.14.3"
ROOT = f"gradle-{VERSION}"
URL = f"https://downloads.gradle.org/distributions/{ROOT}-bin.zip"
SHA256 = "bd71102213493060956ec229d946beee57158dbd89d0e62b91bca0fa2c5f3531"


def download_archive(destination, *, run=subprocess.run):
    if destination.exists() or destination.is_symlink():
        raise ValueError("Download destination already exists")
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        archive = Path(staging) / "gradle.zip"
        command = ["/usr/bin/curl", "--disable", "--fail", "--silent", "--show-error",
                   "--proto", "=https", "--proto-redir", "=https", "--location",
                   "--max-redirs", "5", "--noproxy", "*", "--connect-timeout", "15",
                   "--max-time", "240", "--max-filesize", "268435456",
                   "--output", str(archive), URL]
        run(command, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            cwd=staging, check=True, timeout=250)
        if not archive.is_file():
            raise ValueError("No Gradle archive downloaded")
        archive.rename(destination)


def extract_verified(archive, destination, digest=SHA256):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid SHA-256 pin")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Destination already exists")
    with archive.open("rb") as stream:
        hasher = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        if hasher.hexdigest() != digest:
            raise ValueError("Gradle archive SHA-256 mismatch")
        stream.seek(0)
        with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
            base = Path(staging)
            with zipfile.ZipFile(stream) as z:
                seen = set()
                total = 0
                for entry in z.infolist():
                    parts = PurePosixPath(entry.filename).parts
                    mode = entry.external_attr >> 16
                    kind = stat.S_IFMT(mode)
                    total += entry.file_size
                    if (not parts or parts[0] != ROOT or ".." in parts
                            or "\\" in entry.filename or parts in seen
                            or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                            or (entry.is_dir() and kind == stat.S_IFREG)
                            or (not entry.is_dir() and kind == stat.S_IFDIR)
                            or total > 512 * 1024 * 1024):
                        raise ValueError(f"Unsafe Gradle ZIP member: {entry.filename}")
                    seen.add(parts)
                    target = base.joinpath(*parts)
                    if entry.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with z.open(entry) as source, target.open("xb") as output:
                            shutil.copyfileobj(source, output)
                        target.chmod(0o755 if mode & 0o111 else 0o644)
            home = base / ROOT
            if not os.access(home / "bin/gradle", os.X_OK) or not (home / "bin/gradle").is_file():
                raise ValueError("Gradle launcher missing")
            home.rename(destination)
    return destination


def verifier_environment(home):
    return {"PATH": f"{home / 'bin'}:/usr/bin:/bin",
            "JAVA_HOME": os.environ["JAVA_HOME"],
            "GRADLE_HOME": str(home),
            "GRADLE_USER_HOME": str(home.parent / "user-home"),
            "HOME": str(home.parent), "LC_ALL": "C"}


def verify(home):
    expected = (home / "bin/gradle").resolve(strict=True)
    actual = shutil.which("gradle")
    if not actual or Path(actual).resolve() != expected or not expected.is_relative_to(home.resolve()):
        raise ValueError("Gradle PATH mismatch")
    if os.environ.get("GRADLE_HOME") != str(home):
        raise ValueError("GRADLE_HOME mismatch")
    private_home = home.parent / "user-home"
    if (not private_home.is_dir() or private_home.is_symlink()
            or private_home.resolve() != private_home):
        raise ValueError("Gradle private user home drift")
    if os.environ.get("GRADLE_USER_HOME") != str(private_home):
        raise ValueError("GRADLE_USER_HOME mismatch")
    output = subprocess.check_output([str(expected), "--version"], text=True,
                                     timeout=60, env=verifier_environment(home), cwd=home.parent)
    if not re.search(rf"^Gradle {re.escape(VERSION)}$", output, re.M):
        raise ValueError("Gradle version mismatch")
    print(f"Verified Gradle {VERSION} at {home}")


def main():
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("Gradle runner must be Linux x64")
    if len(sys.argv) != 2 or sys.argv[1] not in ("setup", "verify"):
        raise ValueError("Expected setup or verify")
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    home = temp / "pipebridge-gradle" / ROOT
    if Path(os.environ["JAVA_HOME"]).resolve(strict=True) != Path(os.environ["PIPEBRIDGE_JAVA_PATH"]).resolve(strict=True):
        raise ValueError("Selected JDK home drift")
    if sys.argv[1] == "setup":
        home.parent.mkdir(mode=0o700, exist_ok=False)
        archive = home.parent / "gradle.zip"
        download_archive(archive)
        extract_verified(archive, home)
        archive.unlink()
        (home.parent / "user-home").mkdir(mode=0o700, exist_ok=False)
        os.environ.update(GRADLE_HOME=str(home), GRADLE_USER_HOME=str(home.parent / "user-home"),
                          PATH=f"{home / 'bin'}:{os.environ['PATH']}")
        verify(home)
        with open(os.environ["GITHUB_ENV"], "a") as output:
            output.write(f"GRADLE_HOME={home}\nGRADLE_USER_HOME={home.parent / 'user-home'}\n")
        with open(os.environ["GITHUB_PATH"], "a") as output:
            output.write(f"{home / 'bin'}\n")
    else:
        verify(home)


if __name__ == "__main__":
    main()
