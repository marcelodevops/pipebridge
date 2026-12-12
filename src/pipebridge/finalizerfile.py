"""Bounded file staging for producer and finalizer workspaces on Linux runners."""

from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import stat
from contextlib import ExitStack

MAX_FILE_BYTES = 16 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
_SEGMENT = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def valid_filename(value: object) -> bool:
    return isinstance(value, str) and _SEGMENT.fullmatch(value) is not None


def valid_source_path(value: object) -> bool:
    return (isinstance(value, str) and len(value) <= 240
            and all(valid_filename(part) for part in value.split("/")))


def stage_file(source_root: Path, source: str, destination_root: Path, destination: str) -> None:
    """Copy one regular file between pre-existing roots, without replacing a target.

    Open descendant directories relative to their parents so a concurrent
    symlink replacement cannot redirect the copy. Publish only complete files.
    """
    if not valid_source_path(source) or not valid_filename(destination):
        raise ValueError("invalid finalizer file path")

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = source.split("/")
    with ExitStack() as stack:
        def open_directory(path, parent=None):
            fd = os.open(path, directory_flags, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        source_parent = open_directory(source_root)
        for part in parts[:-1]:
            source_parent = open_directory(part, source_parent)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=source_parent)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("finalizer source must be a regular file with one link")
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError("finalizer source exceeds file size limit")

        target_parent = open_directory(destination_root)
        temporary = ".pipebridge-copy-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=target_parent)
        try:
            with os.fdopen(fd, "wb") as output:
                remaining = MAX_FILE_BYTES
                while chunk := stream.read(min(_CHUNK_BYTES, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("finalizer source exceeds file size limit")
                    output.write(chunk)
            os.link(temporary, destination, src_dir_fd=target_parent,
                    dst_dir_fd=target_parent, follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=target_parent)
