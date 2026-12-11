"""Hosted negative control only; never part of generated workflows."""
import os
from pathlib import Path
import subprocess

from install import download_archive


def inject_connection_failure(command, **kwargs):
    # Same curl, flags, HTTPS endpoint and failure handling. Force its TCP
    # connection to a closed loopback port rather than the Apache server.
    command = command[:2] + ["--connect-to", "downloads.gradle.org:443:127.0.0.1:1"] + command[2:]
    return subprocess.run(command, **kwargs)


destination = Path(os.environ["RUNNER_TEMP"]) / "gradle.zip"
try:
    download_archive(destination, run=inject_connection_failure)
except subprocess.CalledProcessError as error:
    assert error.returncode == 7, f"Unexpected curl exit: {error.returncode}"
    assert not destination.exists()
    print("Expected network connection failure; no archive published", flush=True)
    raise
raise RuntimeError("Network negative control unexpectedly succeeded")
