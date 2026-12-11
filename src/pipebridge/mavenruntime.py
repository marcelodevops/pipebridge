"""Standalone generated Maven runtime; no conversion-time execution."""
import hashlib
import os
import platform
import sys
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile

VERSION = "3.9.11"
ROOT = f"apache-maven-{VERSION}"
URL = f"https://archive.apache.org/dist/maven/maven-3/{VERSION}/binaries/{ROOT}-bin.tar.gz"
SHA512 = "bcfe4fe305c962ace56ac7b5fc7a08b87d5abd8b7e89027ab251069faebee516b0ded8961445d6d91ec1985dfe30f8153268843c89aa392733d1a3ec956c9978"


def download_archive(destination: Path, *, run=subprocess.run) -> None:
    """Fixed HTTPS endpoint; no inherited proxy, curl config or credentials."""
    if destination.exists() or destination.is_symlink():
        raise ValueError("Download destination already exists")
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        archive = Path(staging) / "download.tar.gz"
        command = [
            "/usr/bin/curl", "--disable", "--fail", "--silent", "--show-error",
            "--proto", "=https", "--noproxy", "*", "--connect-timeout", "15",
            "--max-time", "180", "--max-filesize", "33554432",
            "--output", str(archive), URL,
        ]
        run(command, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            cwd=staging, check=True, timeout=190)
        if not archive.is_file():
            raise ValueError("Maven download produced no archive")
        archive.rename(destination)


def verifier_environment(home: Path) -> dict[str, str]:
    """Version probe only; not a sandbox for migrated build commands."""
    return {
        "PATH": f"{home / 'bin'}:/usr/bin:/bin",
        "JAVA_HOME": os.environ["JAVA_HOME"],
        "MAVEN_HOME": str(home),
        "MAVEN_SKIP_RC": "1",
        "HOME": str(home.parent),
        "LC_ALL": "C",
    }


def extract_verified(archive: Path, destination: Path, digest: str = SHA512) -> Path:
    if not re.fullmatch(r"[0-9a-f]{128}", digest):
        raise ValueError("Invalid SHA-512 pin")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Destination already exists")
    with archive.open("rb") as stream:
        hasher = hashlib.sha512()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        if hasher.hexdigest() != digest:
            raise ValueError("Maven archive SHA-512 mismatch")
        stream.seek(0)
        with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
            base = Path(staging)
            with tarfile.open(fileobj=stream, mode="r:gz") as tar:
                seen = {}
                for entry in tar:
                    parts = PurePosixPath(entry.name).parts
                    if (not parts or parts[0] != ROOT or ".." in parts
                            or not (entry.isdir() or entry.isfile())):
                        raise ValueError(f"Unsafe Maven archive member: {entry.name}")
                    if parts in seen:
                        if seen[parts] and entry.isdir():
                            continue  # Maven archives may repeat directory headers.
                        raise ValueError(f"Unsafe duplicate Maven archive member: {entry.name}")
                    seen[parts] = entry.isdir()
                    target = base.joinpath(*parts)
                    if entry.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with tar.extractfile(entry) as source, target.open("xb") as output:
                            shutil.copyfileobj(source, output)
                        target.chmod(0o755 if entry.mode & 0o111 else 0o644)
            home = base / ROOT
            if not (home / "bin/mvn").is_file() or not os.access(home / "bin/mvn", os.X_OK):
                raise ValueError("Maven executable missing")
            home.rename(destination)
    return destination


def verify(home: Path) -> None:
    expected = (home / "bin/mvn").resolve(strict=True)
    if not expected.is_relative_to(home.resolve()) or not expected.is_file():
        raise ValueError("Maven executable escapes selected home")
    actual = shutil.which("mvn")
    if not actual or Path(actual).resolve() != expected:
        raise ValueError("Maven PATH mismatch")
    if os.environ.get("MAVEN_HOME") != str(home):
        raise ValueError("MAVEN_HOME mismatch")
    output = subprocess.check_output([str(expected), "--version"], text=True, timeout=30,
                                     env=verifier_environment(home), cwd=home.parent)
    clean = re.sub(r"\x1b\[[0-9;]*m", "", output)
    if not re.search(rf"^Apache Maven {re.escape(VERSION)}(?:\s|$)", clean, re.M):
        raise ValueError("Maven version mismatch")
    reported = re.search(r"^Maven home: (.+)$", clean, re.M)
    if not reported or Path(reported.group(1)).resolve() != home.resolve():
        raise ValueError("Maven reported home mismatch")
    print(f"Verified Apache Maven {VERSION} at {home}")


def main():
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("Maven runner must be Linux x64")
    if len(sys.argv) != 2 or sys.argv[1] not in ("setup", "verify"):
        raise ValueError("Expected setup or verify")
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    home = temp / "pipebridge-maven" / ROOT
    if Path(os.environ["JAVA_HOME"]).resolve(strict=True) != Path(os.environ["PIPEBRIDGE_JAVA_PATH"]).resolve(strict=True):
        raise ValueError("Selected JDK home drift")
    if sys.argv[1] == "setup":
        home.parent.mkdir(mode=0o700, exist_ok=False)
        archive = home.parent / "maven.tar.gz"
        download_archive(archive)
        extract_verified(archive, home)
        archive.unlink()
        os.environ["MAVEN_HOME"] = str(home)
        os.environ["PATH"] = f"{home / 'bin'}:{os.environ['PATH']}"
        verify(home)
        with open(os.environ["GITHUB_ENV"], "a") as output:
            output.write(f"MAVEN_HOME={home}\nMAVEN_SKIP_RC=1\n")
        with open(os.environ["GITHUB_PATH"], "a") as output:
            output.write(f"{home / 'bin'}\n")
    else:
        if os.environ.get("MAVEN_SKIP_RC") != "1":
            raise ValueError("Maven RC isolation drift")
        verify(home)


if __name__ == "__main__":
    main()
